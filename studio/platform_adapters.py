"""Official-platform publishing adapters using stdlib HTTP and keyring secrets.

TikTok requires per-post user consent and a creator-info preflight. Instagram
and Facebook Reels require a publicly reachable media URL. YouTube supports a
resumable upload from a local file. Nothing is sent unless a valid platform
credential and required publishing policy are configured.
"""

import http.client
import json
import math
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from .social_credentials import get_secret


class PlatformNotConfigured(RuntimeError):
    pass


class PlatformPublishError(RuntimeError):
    pass


class ConsentRequired(PlatformPublishError):
    pass


class PublicMediaRequired(PlatformPublishError):
    pass


def _json_request(url, method="POST", token=None, payload=None, timeout=45):
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        body = exc.read(2000).decode("utf-8", errors="replace")
        raise PlatformPublishError(
            f"Platform API returned HTTP {exc.code}: {body}"
        ) from exc
    except (URLError, TimeoutError) as exc:
        raise PlatformPublishError(
            f"Platform API connection failed: {type(exc).__name__}"
        ) from exc
    try:
        result = json.loads(raw.decode("utf-8")) if raw else {}
    except json.JSONDecodeError as exc:
        raise PlatformPublishError("Platform API returned invalid JSON.") from exc
    if not isinstance(result, dict):
        raise PlatformPublishError("Platform API returned an unexpected response.")
    return result


def _require(platform, name):
    value = get_secret(platform, name)
    if not value:
        raise PlatformNotConfigured(
            f"{platform} credential '{name}' is not configured in the OS keyring."
        )
    return value


def _tiktok_creator_info(token):
    response = _json_request(
        "https://open.tiktokapis.com/v2/post/publish/creator_info/query/",
        token=token,
        payload={},
    )
    error = response.get("error") or {}
    if error.get("code") not in (None, "ok"):
        raise PlatformPublishError(
            f"TikTok creator-info query failed: {error.get('message', error.get('code'))}"
        )
    data = response.get("data")
    if not isinstance(data, dict) or not data.get("privacy_level_options"):
        raise PlatformPublishError("TikTok did not return creator privacy options.")
    return data


def publish_tiktok_video(video_path, marketing, consent):
    """Direct-post to TikTok after per-post consent and creator preflight."""
    token = _require("tiktok", "access_token")
    _require("tiktok", "open_id")
    if not isinstance(consent, dict) or consent.get("confirmed") is not True:
        raise ConsentRequired(
            "TikTok requires explicit consent for this individual post."
        )
    creator = _tiktok_creator_info(token)
    privacy = consent.get("privacy_level")
    if privacy not in creator["privacy_level_options"]:
        raise ConsentRequired(
            "The selected TikTok privacy level is not available for this creator."
        )
    path = Path(video_path)
    if not path.is_file() or path.suffix.lower() != ".mp4":
        raise PlatformPublishError("TikTok requires an existing MP4 file.")
    size = path.stat().st_size
    if size <= 0:
        raise PlatformPublishError("TikTok video file is empty.")
    chunk_size = size if size <= 64 * 1024 * 1024 else 10 * 1024 * 1024
    count = math.ceil(size / chunk_size)
    caption = marketing["platforms"]["tiktok"]["caption"]
    hashtags = marketing["platforms"]["tiktok"].get("hashtags", [])
    title = (caption + " " + " ".join(hashtags)).strip()[:2200]
    init = _json_request(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        token=token,
        payload={
            "post_info": {
                "title": title,
                "privacy_level": privacy,
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
                "video_cover_timestamp_ms": 1000,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": chunk_size,
                "total_chunk_count": count,
            },
        },
    )
    error = init.get("error") or {}
    data = init.get("data") or {}
    upload_url = data.get("upload_url")
    publish_id = data.get("publish_id")
    if error.get("code") != "ok" or not publish_id or not upload_url:
        raise PlatformPublishError(
            f"TikTok post initialization failed: {error.get('message', 'No upload URL returned.')}"
        )
    parsed = urlsplit(upload_url)
    if parsed.scheme != "https" or parsed.hostname != "open-upload.tiktokapis.com":
        raise PlatformPublishError("TikTok returned an unexpected upload host.")
    with path.open("rb") as media:
        start = 0
        while True:
            chunk = media.read(chunk_size)
            if not chunk:
                break
            end = start + len(chunk) - 1
            req = Request(
                upload_url,
                data=chunk,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                },
                method="PUT",
            )
            try:
                with urlopen(req, timeout=120) as response:
                    if response.status not in (200, 201, 206):
                        raise PlatformPublishError(
                            f"TikTok media upload returned HTTP {response.status}."
                        )
            except HTTPError as exc:
                raise PlatformPublishError(
                    f"TikTok media upload failed with HTTP {exc.code}."
                ) from exc
            start = end + 1
    return {
        "status": "processing",
        "remote_publish_id": publish_id,
        "creator_username": creator.get("creator_username", ""),
        "message": "TikTok accepted the upload; processing must be checked before marking published.",
    }


def poll_tiktok_publish(publish_id):
    token = _require("tiktok", "access_token")
    response = _json_request(
        "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
        token=token,
        payload={"publish_id": publish_id},
    )
    error = response.get("error") or {}
    if error.get("code") != "ok":
        raise PlatformPublishError(
            f"TikTok status query failed: {error.get('message', error.get('code'))}"
        )
    data = response.get("data") or {}
    status = data.get("status", "UNKNOWN")
    if status == "PUBLISH_COMPLETE":
        ids = data.get("publicaly_available_post_id") or data.get("publicly_available_post_id") or []
        post_id = ids[0] if ids else None
        return {
            "status": "published" if post_id else "completed_unlisted",
            "post_id": post_id,
            "url": f"https://www.tiktok.com/@{data.get('creator_username', '')}/video/{post_id}" if post_id else None,
            "remote_publish_id": publish_id,
        }
    if status in {"FAILED", "SEND_TO_USER_INBOX"}:
        return {"status": "failed", "remote_publish_id": publish_id,
                "error": data.get("fail_reason", status)}
    return {"status": "processing", "remote_publish_id": publish_id,
            "processing_status": status}


def _youtube_access_token():
    access = get_secret("youtube", "access_token")
    refresh = get_secret("youtube", "refresh_token")
    if not refresh:
        if access:
            return access
        raise PlatformNotConfigured("YouTube OAuth access/refresh token is not configured.")
    client_id = _require("youtube", "client_id")
    client_secret = _require("youtube", "client_secret")
    payload = urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    request = Request(
        "https://oauth2.googleapis.com/token",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=45) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise PlatformPublishError(
            f"Could not refresh YouTube OAuth token: {type(exc).__name__}"
        ) from exc
    token = data.get("access_token")
    if not token:
        raise PlatformPublishError("Google did not return a refreshed access token.")
    from .social_credentials import set_secret
    set_secret("youtube", "access_token", token)
    return token


def _stream_https_put(url, file_path, token, content_type="video/mp4"):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise PlatformPublishError("YouTube returned an invalid resumable upload URL.")
    target = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    path = Path(file_path)
    size = path.stat().st_size
    conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=180)
    try:
        conn.putrequest("PUT", target)
        conn.putheader("Authorization", f"Bearer {token}")
        conn.putheader("Content-Type", content_type)
        conn.putheader("Content-Length", str(size))
        conn.endheaders()
        with path.open("rb") as media:
            while True:
                chunk = media.read(1024 * 1024)
                if not chunk:
                    break
                conn.send(chunk)
        response = conn.getresponse()
        raw = response.read(5000)
        if response.status not in (200, 201):
            raise PlatformPublishError(
                f"YouTube upload returned HTTP {response.status}: "
                f"{raw.decode('utf-8', errors='replace')[:1000]}"
            )
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def publish_youtube_video(video_path, marketing):
    token = _youtube_access_token()
    privacy = get_secret("youtube", "privacy")
    if privacy not in {"private", "unlisted", "public"}:
        raise PlatformNotConfigured(
            "Set an explicit YouTube privacy policy (private, unlisted or public) in the keyring."
        )
    path = Path(video_path)
    if not path.is_file() or path.suffix.lower() != ".mp4":
        raise PlatformPublishError("YouTube upload requires an existing MP4 file.")
    if path.stat().st_size <= 0:
        raise PlatformPublishError("YouTube video file is empty.")
    meta = marketing["platforms"]["youtube"]
    metadata = {
        "snippet": {
            "title": meta["title"][:100],
            "description": meta["description"][:5000],
            "tags": meta.get("tags", [])[:500],
            "categoryId": "24",
        },
        "status": {"privacyStatus": privacy},
    }
    init_url = (
        "https://www.googleapis.com/upload/youtube/v3/videos"
        "?uploadType=resumable&part=snippet,status"
    )
    request = Request(
        init_url,
        data=json.dumps(metadata).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": "video/mp4",
            "X-Upload-Content-Length": str(path.stat().st_size),
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=45) as response:
            upload_url = response.headers.get("Location")
    except Exception as exc:
        raise PlatformPublishError(
            f"YouTube upload initialization failed: {type(exc).__name__}"
        ) from exc
    if not upload_url:
        raise PlatformPublishError("YouTube did not return a resumable upload URL.")
    result = _stream_https_put(upload_url, path, token)
    video_id = result.get("id")
    if not video_id:
        raise PlatformPublishError("YouTube upload response did not include a video ID.")
    return {
        "status": "published",
        "post_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "privacy": privacy,
    }


def _meta_graph_version(platform):
    return get_secret(platform, "graph_version") or "v27.0"


def _meta_post(platform, path, params):
    token = _require(platform, "access_token")
    url = f"https://graph.facebook.com/{_meta_graph_version(platform)}/{path}"
    request = Request(
        url,
        data=urlencode({**params, "access_token": token}).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read(2000).decode("utf-8", errors="replace")
        raise PlatformPublishError(f"Meta API returned HTTP {exc.code}: {body}") from exc
    except Exception as exc:
        raise PlatformPublishError(f"Meta API request failed: {type(exc).__name__}") from exc
    if not isinstance(result, dict) or result.get("error"):
        raise PlatformPublishError("Meta API rejected the publishing request.")
    return result


def publish_instagram_reel(marketing, public_media_url):
    """Create and publish a Reel from a publicly reachable HTTPS media URL."""
    token = _require("instagram", "access_token")
    user_id = _require("instagram", "user_id")
    if not public_media_url or urlsplit(public_media_url).scheme != "https":
        raise PublicMediaRequired(
            "Instagram Reels requires a publicly reachable HTTPS video URL. Local-only media hosting is not configured."
        )
    caption = marketing["platforms"]["instagram"]["caption"]
    hashtags = marketing["platforms"]["instagram"].get("hashtags", [])
    container = _meta_post(
        "instagram", f"{user_id}/media",
        {
            "media_type": "REELS",
            "video_url": public_media_url,
            "caption": (caption + " " + " ".join(hashtags))[:2200],
            "share_to_feed": "true",
        },
    )
    container_id = container.get("id")
    if not container_id:
        raise PlatformPublishError("Instagram did not return a Reel container ID.")
    return {"status": "processing", "container_id": container_id}


def poll_instagram_reel(container_id):
    token = _require("instagram", "access_token")
    user_id = _require("instagram", "user_id")
    url = (
        f"https://graph.facebook.com/{_meta_graph_version('instagram')}/"
        f"{container_id}?fields=status_code,status&access_token={token}"
    )
    try:
        with urlopen(Request(url), timeout=45) as response:
            result = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise PlatformPublishError(f"Instagram status query failed: {type(exc).__name__}") from exc
    status = result.get("status_code")
    if status == "ERROR":
        return {"status": "failed", "error": result.get("status", "Container processing failed.")}
    if status != "FINISHED":
        return {"status": "processing", "container_id": container_id, "processing_status": status}
    published = _meta_post(
        "instagram", f"{user_id}/media_publish", {"creation_id": container_id}
    )
    media_id = published.get("id")
    if not media_id:
        raise PlatformPublishError("Instagram publish response omitted media ID.")
    return {"status": "published", "post_id": media_id}


def publish_facebook_video(marketing, public_media_url):
    page_id = _require("facebook", "page_id")
    if not public_media_url or urlsplit(public_media_url).scheme != "https":
        raise PublicMediaRequired(
            "Facebook URL-based publishing requires a publicly reachable HTTPS video URL."
        )
    meta = marketing["platforms"]["facebook"]
    result = _meta_post(
        "facebook", f"{page_id}/videos",
        {
            "file_url": public_media_url,
            "title": marketing["platforms"]["youtube"]["title"][:100],
            "description": (
                meta["caption"] + " " + " ".join(meta.get("hashtags", []))
            )[:5000],
        },
    )
    video_id = result.get("id")
    if not video_id:
        raise PlatformPublishError("Facebook did not return a video ID.")
    return {
        "status": "published",
        "post_id": video_id,
        "url": f"https://www.facebook.com/{page_id}/videos/{video_id}",
    }
