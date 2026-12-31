"""Distribution Agent and durable per-platform publishing queue."""

import json
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from .db import connect, log_event
from .media_verifier import verify_incoming_video
from .platform_adapters import (
    ConsentRequired,
    PlatformNotConfigured,
    PlatformPublishError,
    PublicMediaRequired,
    poll_instagram_reel,
    poll_tiktok_publish,
    publish_facebook_video,
    publish_instagram_reel,
    publish_tiktok_video,
    publish_youtube_video,
)
from .production_pipeline import get_episode_pipeline, record_distribution_result


def init_distribution_schema(db_path):
    with closing(connect(db_path)) as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS distribution_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                remote_id TEXT NOT NULL DEFAULT '',
                result_json TEXT NOT NULL DEFAULT '{}',
                error TEXT NOT NULL DEFAULT '',
                attempts INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(episode_id, platform),
                FOREIGN KEY(episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_distribution_jobs_status
            ON distribution_jobs(status, updated_at);

            CREATE TABLE IF NOT EXISTS distribution_consents (
                episode_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                privacy_level TEXT NOT NULL DEFAULT '',
                confirmed INTEGER NOT NULL DEFAULT 0,
                confirmed_at TEXT,
                PRIMARY KEY(episode_id, platform),
                FOREIGN KEY(episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS distribution_media_urls (
                episode_id INTEGER PRIMARY KEY,
                public_media_url TEXT NOT NULL,
                confirmed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(episode_id) REFERENCES episodes(id) ON DELETE CASCADE
            );
            """
        )
        db.commit()


def queue_approved_episode(db_path, episode_id):
    pipeline = get_episode_pipeline(db_path, episode_id)
    if not pipeline or pipeline["state"] != "distribution_pending":
        raise ValueError("Only QC-approved episodes with a marketing package can be queued.")
    if pipeline["qc_report"].get("decision") != "pass":
        raise ValueError("A passing QC report is required before distribution.")
    package = pipeline.get("marketing_package") or {}
    platforms = package.get("platforms")
    required = {"youtube", "tiktok", "instagram", "facebook"}
    if not isinstance(platforms, dict) or not required.issubset(platforms):
        raise ValueError("Complete platform-specific marketing metadata is required.")
    init_distribution_schema(db_path)
    with closing(connect(db_path)) as db:
        for platform in sorted(required):
            db.execute(
                """
                INSERT OR IGNORE INTO distribution_jobs(episode_id, platform, status)
                VALUES (?, ?, 'queued')
                """,
                (episode_id, platform),
            )
        db.commit()
    return list_distribution_jobs(db_path, episode_id)


def set_distribution_consent(db_path, episode_id, platform, privacy_level):
    """Record per-post consent required by TikTok's Direct Post API."""
    if platform != "tiktok":
        raise ValueError("Per-post privacy consent is currently required only for TikTok.")
    if privacy_level not in {
        "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS",
        "FOLLOWER_OF_CREATOR", "SELF_ONLY",
    }:
        raise ValueError("Unsupported TikTok privacy level.")
    pipeline = get_episode_pipeline(db_path, episode_id)
    if not pipeline or pipeline["state"] != "distribution_pending":
        raise ValueError("TikTok consent can only be recorded for a QC-approved episode.")
    init_distribution_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute(
            """
            INSERT INTO distribution_consents(
                episode_id, platform, privacy_level, confirmed, confirmed_at
            ) VALUES (?, ?, ?, 1, CURRENT_TIMESTAMP)
            ON CONFLICT(episode_id, platform) DO UPDATE SET
                privacy_level=excluded.privacy_level,
                confirmed=1,
                confirmed_at=CURRENT_TIMESTAMP
            """,
            (episode_id, platform, privacy_level),
        )
        db.execute(
            "UPDATE distribution_jobs SET status='queued', error='', updated_at=CURRENT_TIMESTAMP "
            "WHERE episode_id=? AND platform='tiktok' AND status='blocked'",
            (episode_id,),
        )
        db.commit()
    return True


def set_public_media_url(db_path, episode_id, public_media_url):
    """Store a publicly reachable HTTPS URL for Meta's URL-pull workflows."""
    parsed = urlsplit(str(public_media_url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Public media URL must be a valid HTTPS URL.")
    pipeline = get_episode_pipeline(db_path, episode_id)
    if not pipeline or pipeline["state"] != "distribution_pending":
        raise ValueError("A public media URL can only be set for a QC-approved episode.")
    init_distribution_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute(
            """
            INSERT INTO distribution_media_urls(episode_id, public_media_url)
            VALUES (?, ?)
            ON CONFLICT(episode_id) DO UPDATE SET
                public_media_url=excluded.public_media_url,
                confirmed_at=CURRENT_TIMESTAMP
            """,
            (episode_id, public_media_url.strip()),
        )
        db.execute(
            "UPDATE distribution_jobs SET status='queued', error='', updated_at=CURRENT_TIMESTAMP "
            "WHERE episode_id=? AND platform IN ('instagram', 'facebook') AND status='blocked'",
            (episode_id,),
        )
        db.commit()
    return True


def list_distribution_jobs(db_path, episode_id=None):
    init_distribution_schema(db_path)
    with closing(connect(db_path)) as db:
        if episode_id is None:
            rows = db.execute(
                "SELECT * FROM distribution_jobs ORDER BY id DESC LIMIT 100"
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM distribution_jobs WHERE episode_id=? ORDER BY platform",
                (episode_id,),
            ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["result"] = json.loads(item.pop("result_json"))
        result.append(item)
    return result


def _save_job(db_path, job_id, status, remote_id="", result=None, error=""):
    with closing(connect(db_path)) as db:
        db.execute(
            """
            UPDATE distribution_jobs
            SET status=?, remote_id=?, result_json=?, error=?,
                attempts=attempts+1, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (
                status,
                remote_id or "",
                json.dumps(result or {}, ensure_ascii=False),
                str(error)[:2000],
                job_id,
            ),
        )
        db.commit()


def _episode_media(db_path, pipeline):
    root = Path(db_path).resolve().parent.parent
    media_root = root / "media"
    metadata = verify_incoming_video(pipeline["media_path"], media_root)
    path = (media_root / pipeline["media_path"]).resolve(strict=True)
    path.relative_to((media_root / "incoming").resolve(strict=True))
    return path, metadata


def _publish_job(db_path, job, pipeline, media_path, package, consent, public_url):
    platform = job["platform"]
    result = {}
    remote_id = job["remote_id"]
    if platform == "youtube":
        result = publish_youtube_video(media_path, package)
    elif platform == "tiktok":
        if job["status"] == "processing" and remote_id:
            result = poll_tiktok_publish(remote_id)
        else:
            result = publish_tiktok_video(media_path, package, consent)
    elif platform == "instagram":
        if job["status"] == "processing" and remote_id:
            result = poll_instagram_reel(remote_id)
        else:
            result = publish_instagram_reel(package, public_url)
    elif platform == "facebook":
        result = publish_facebook_video(package, public_url)
    else:
        raise ValueError(f"Unsupported platform: {platform}")

    status = result.get("status")
    if status == "published":
        _save_job(db_path, job["id"], "published",
                  remote_id=result.get("remote_publish_id") or result.get("container_id") or result.get("post_id", ""),
                  result=result)
    elif status == "processing":
        _save_job(db_path, job["id"], "processing",
                  remote_id=result.get("remote_publish_id") or result.get("container_id", remote_id),
                  result=result)
    elif status == "failed":
        _save_job(db_path, job["id"], "failed", remote_id=remote_id,
                  result=result, error=result.get("error", "Platform reported failure."))
    else:
        _save_job(db_path, job["id"], "failed", remote_id=remote_id,
                  result=result, error="Platform did not confirm a publication status.")
    return result


def run_once(db_path, agent_id):
    """Process one platform hand-off; successful platforms are never re-uploaded."""
    init_distribution_schema(db_path)
    with connect(db_path) as db:
        agent = db.execute(
            "SELECT id, name, role, status FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone()
    if not agent:
        raise ValueError("Distribution Agent does not exist.")
    if agent["status"] != "active":
        raise ValueError("Paused Distribution Agents cannot publish.")
    if "distribution" not in (agent["name"] + " " + agent["role"]).lower():
        raise ValueError("This worker is restricted to Distribution Agents.")

    with connect(db_path) as db:
        job = db.execute(
            """
            SELECT j.* FROM distribution_jobs j
            JOIN episode_pipeline p ON p.episode_id=j.episode_id
            WHERE p.state='distribution_pending'
              AND j.status IN ('queued', 'processing')
            ORDER BY CASE j.status WHEN 'processing' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END,
                     j.created_at, j.id
            LIMIT 1
            """
        ).fetchone()
        if not job:
            episode = db.execute(
                "SELECT episode_id FROM episode_pipeline WHERE state='distribution_pending' "
                "ORDER BY updated_at LIMIT 1"
            ).fetchone()
    if not job:
        if episode:
            existing = list_distribution_jobs(db_path, episode["episode_id"])
            if not existing:
                queue_approved_episode(db_path, episode["episode_id"])
                return {"status": "queued", "episode_id": episode["episode_id"]}
            return {
                "status": "blocked",
                "episode_id": episode["episode_id"],
                "message": "All remaining platform jobs are blocked or failed; configure access/consent and retry explicitly.",
                "jobs": existing,
            }
        return {"status": "idle", "message": "No QC-approved episodes await distribution."}

    job = dict(job)
    pipeline = get_episode_pipeline(db_path, job["episode_id"])
    if not pipeline or pipeline["state"] != "distribution_pending":
        raise ValueError("Distribution job lost its QC-approved pipeline state.")
    package = pipeline["marketing_package"]
    try:
        media_path, _metadata = _episode_media(db_path, pipeline)
        with connect(db_path) as db:
            consent_row = db.execute(
                "SELECT * FROM distribution_consents WHERE episode_id=? AND platform=? AND confirmed=1",
                (job["episode_id"], job["platform"]),
            ).fetchone()
            url_row = db.execute(
                "SELECT public_media_url FROM distribution_media_urls WHERE episode_id=?",
                (job["episode_id"],),
            ).fetchone()
        consent = dict(consent_row) if consent_row else None
        public_url = url_row["public_media_url"] if url_row else None
        result = _publish_job(
            db_path, job, pipeline, media_path, package, consent, public_url
        )
    except (PlatformNotConfigured, ConsentRequired, PublicMediaRequired) as exc:
        _save_job(db_path, job["id"], "blocked", remote_id=job["remote_id"],
                  result={}, error=str(exc))
        return {"status": "blocked", "platform": job["platform"], "reason": str(exc)}
    except Exception as exc:
        _save_job(db_path, job["id"], "failed", remote_id=job["remote_id"],
                  result={}, error=f"{type(exc).__name__}: {exc}")
        return {"status": "failed", "platform": job["platform"],
                "reason": f"{type(exc).__name__}: {exc}"}

    jobs = list_distribution_jobs(db_path, job["episode_id"])
    if jobs and all(item["status"] == "published" for item in jobs):
        results = {item["platform"]: item["result"] for item in jobs}
        record_distribution_result(db_path, job["episode_id"], results)
        log_event(
            db_path, "Episode distributed to all target platforms",
            f"Episode #{job['episode_id']}: {', '.join(sorted(results))}",
        )
    return {"status": result.get("status"), "platform": job["platform"],
            "episode_id": job["episode_id"], "result": result}


def retry_distribution_job(db_path, episode_id, platform):
    init_distribution_schema(db_path)
    with closing(connect(db_path)) as db:
        cursor = db.execute(
            """
            UPDATE distribution_jobs
            SET status='queued', error='', updated_at=CURRENT_TIMESTAMP
            WHERE episode_id=? AND platform=? AND status IN ('failed', 'blocked')
            """,
            (episode_id, platform),
        )
        db.commit()
    if cursor.rowcount != 1:
        raise ValueError("No failed or blocked distribution job exists for that platform.")
    return True
