"""Platform analytics collectors and Analytics Agent."""

import json
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .ai_service import generate_text
from .db import connect, log_event
from .platform_adapters import _meta_graph_version, _youtube_access_token
from .social_credentials import get_secret


ANALYTICS_SYSTEM = """
You are the TRIPPIE AI STUDIO Analytics Agent. Analyse only the supplied,
measured platform data. Never invent missing metrics, attribute causation
without evidence, or compare incompatible metric definitions as if identical.

Report:
- total measured posts and the exact period covered;
- views/reach, likes, comments, shares, saves, watch time and average view time
  only where actually supplied;
- platform-by-platform performance, with scope/coverage caveats;
- trends only where repeated snapshots or comparable periods support them;
- useful content/category hypotheses, clearly labelled as hypotheses;
- recommendations that are proportionate to sample size and data age.

If less than 30 days of comparable data exists, explicitly say that strategic
recommendations are preliminary and request more data. Do not recommend spend,
paid promotion, or changes to publishing permissions.
"""

METRIC_FIELDS = (
    "views", "reach", "impressions", "likes", "comments", "shares",
    "saves", "complete_views", "watch_minutes", "avg_watch_seconds", "followers_gained",
)


def init_analytics_schema(db_path):
    with closing(connect(db_path)) as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS platform_metrics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                post_id TEXT NOT NULL,
                episode_id INTEGER,
                metric_date TEXT NOT NULL,
                period_start TEXT NOT NULL DEFAULT '',
                period_end TEXT NOT NULL DEFAULT '',
                metric_scope TEXT NOT NULL DEFAULT 'lifetime_snapshot',
                views REAL,
                reach REAL,
                impressions REAL,
                likes REAL,
                comments REAL,
                shares REAL,
                saves REAL,
                complete_views REAL,
                watch_minutes REAL,
                avg_watch_seconds REAL,
                followers_gained REAL,
                raw_json TEXT NOT NULL DEFAULT '{}',
                collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(platform, post_id, metric_date, metric_scope),
                FOREIGN KEY(episode_id) REFERENCES episodes(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_platform_metrics_date
            ON platform_metrics(platform, metric_date);
            CREATE TABLE IF NOT EXISTS analytics_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_type TEXT NOT NULL,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                report_path TEXT NOT NULL,
                summary_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        db.commit()


def _request_json(url, token, method="GET", payload=None, timeout=60):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except HTTPError as exc:
        body = exc.read(1500).decode("utf-8", errors="replace")
        raise RuntimeError(f"Analytics API HTTP {exc.code}: {body}") from exc
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Analytics API connection failed: {type(exc).__name__}") from exc
    try:
        result = json.loads(raw.decode("utf-8")) if raw else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError("Analytics API returned invalid JSON.") from exc
    if not isinstance(result, dict):
        raise RuntimeError("Analytics API returned an unexpected response.")
    if result.get("error"):
        raise RuntimeError("Analytics API rejected the request: " + str(result["error"])[:500])
    return result


def _number(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def save_metric_snapshot(
    db_path, platform, post_id, metrics, *,
    episode_id=None, metric_date=None, period_start="",
    period_end="", metric_scope="lifetime_snapshot", raw=None,
):
    if platform not in {"youtube", "tiktok", "instagram", "facebook"}:
        raise ValueError("Unsupported analytics platform.")
    if not isinstance(post_id, str) or not post_id.strip():
        raise ValueError("A real platform post ID is required.")
    if not isinstance(metrics, dict):
        raise ValueError("Metrics must be a dictionary.")
    values = {}
    for field in METRIC_FIELDS:
        value = _number(metrics.get(field))
        if value is not None and value < 0:
            raise ValueError(f"{field} cannot be negative.")
        values[field] = value
    metric_date = metric_date or date.today().isoformat()
    init_analytics_schema(db_path)
    columns = ", ".join(METRIC_FIELDS)
    placeholders = ", ".join("?" for _ in METRIC_FIELDS)
    updates = ", ".join(f"{field}=excluded.{field}" for field in METRIC_FIELDS)
    with closing(connect(db_path)) as db:
        db.execute(
            f"""
            INSERT INTO platform_metrics(
                platform, post_id, episode_id, metric_date, period_start,
                period_end, metric_scope, {columns}, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, {placeholders}, ?)
            ON CONFLICT(platform, post_id, metric_date, metric_scope)
            DO UPDATE SET {updates}, raw_json=excluded.raw_json,
                collected_at=CURRENT_TIMESTAMP
            """,
            (
                platform, post_id, episode_id, metric_date, period_start,
                period_end, metric_scope,
                *[values[field] for field in METRIC_FIELDS],
                json.dumps(raw or {}, ensure_ascii=False),
            ),
        )
        db.commit()
    return values


def _published_posts(db_path, platform=None):
    with closing(connect(db_path)) as db:
        sql = """
            SELECT j.episode_id, j.platform, j.result_json, e.title
            FROM distribution_jobs j
            JOIN episodes e ON e.id=j.episode_id
            WHERE j.status='published'
        """
        args = ()
        if platform:
            sql += " AND j.platform=?"
            args = (platform,)
        rows = db.execute(sql, args).fetchall()
    posts = []
    for row in rows:
        result = json.loads(row["result_json"] or "{}")
        post_id = result.get("post_id")
        if post_id:
            posts.append({
                "episode_id": row["episode_id"],
                "platform": row["platform"],
                "post_id": str(post_id),
                "title": row["title"],
            })
    return posts


def collect_youtube_metrics(db_path, start_date, end_date):
    token = _youtube_access_token()
    posts = _published_posts(db_path, "youtube")
    if not posts:
        return 0
    query = urlencode({
        "ids": "channel==MINE",
        "startDate": start_date,
        "endDate": end_date,
        "metrics": "views,likes,comments,shares,estimatedMinutesWatched,averageViewDuration",
        "dimensions": "video",
        "sort": "-views",
        "maxResults": "200",
    })
    result = _request_json(
        "https://youtubeanalytics.googleapis.com/v2/reports?" + query,
        token,
    )
    headers = [item.get("name") for item in result.get("columnHeaders", [])]
    saved = 0
    post_map = {post["post_id"]: post for post in posts}
    for row in result.get("rows", []):
        item = dict(zip(headers, row))
        video_id = str(item.get("video"))
        post = post_map.get(video_id)
        if not post:
            continue
        metrics = {
            "views": item.get("views"),
            "likes": item.get("likes"),
            "comments": item.get("comments"),
            "shares": item.get("shares"),
            "watch_minutes": item.get("estimatedMinutesWatched"),
            "avg_watch_seconds": item.get("averageViewDuration"),
        }
        save_metric_snapshot(
            db_path, "youtube", video_id, metrics,
            episode_id=post["episode_id"], metric_date=end_date,
            period_start=start_date, period_end=end_date,
            metric_scope="period", raw=item,
        )
        saved += 1
    return saved


def collect_tiktok_metrics(db_path):
    token = get_secret("tiktok", "access_token")
    if not token:
        raise RuntimeError("TikTok access token is not configured.")
    posts = _published_posts(db_path, "tiktok")
    saved = 0
    for offset in range(0, len(posts), 20):
        batch = posts[offset:offset + 20]
        query = urlencode({"fields": "id,title,share_url,view_count,like_count,comment_count,share_count"})
        result = _request_json(
            "https://open.tiktokapis.com/v2/video/query/?" + query,
            token,
            method="POST",
            payload={"filters": {"video_ids": [item["post_id"] for item in batch]}},
        )
        error = result.get("error") or {}
        if error.get("code") not in (None, 0, "ok"):
            raise RuntimeError(f"TikTok analytics error: {error.get('message', error.get('code'))}")
        by_id = {item["post_id"]: item for item in batch}
        for video in (result.get("data") or {}).get("videos", []):
            post_id = str(video.get("id"))
            post = by_id.get(post_id)
            if not post:
                continue
            save_metric_snapshot(
                db_path, "tiktok", post_id,
                {
                    "views": video.get("view_count"),
                    "likes": video.get("like_count"),
                    "comments": video.get("comment_count"),
                    "shares": video.get("share_count"),
                },
                episode_id=post["episode_id"],
                metric_scope="lifetime_snapshot",
                raw=video,
            )
            saved += 1
    return saved


def _meta_metrics(platform, post_id, metrics):
    token = get_secret(platform, "access_token")
    if not token:
        raise RuntimeError(f"{platform} access token is not configured.")
    version = get_secret(platform, "graph_version") or "v27.0"
    query = urlencode({"metric": ",".join(metrics)})
    url = f"https://graph.facebook.com/{version}/{post_id}/"
    if platform == "instagram":
        url += "insights?"
    else:
        url += "video_insights?"
    result = _request_json(url + query, token)
    output = {}
    for item in result.get("data", []):
        name = item.get("name")
        values = item.get("values") or []
        if name and values:
            output[name] = values[-1].get("value")
    return output, result


def collect_meta_metrics(db_path, platform):
    if platform not in {"instagram", "facebook"}:
        raise ValueError("Meta collector supports Instagram and Facebook.")
    posts = _published_posts(db_path, platform)
    saved = 0
    for post in posts:
        if platform == "instagram":
            names = ["views", "reach", "likes", "comments", "shares", "saved", "total_interactions"]
            metrics, raw = _meta_metrics(platform, post["post_id"], names)
            mapped = {
                "views": metrics.get("views"),
                "reach": metrics.get("reach"),
                "likes": metrics.get("likes"),
                "comments": metrics.get("comments"),
                "shares": metrics.get("shares"),
                "saves": metrics.get("saved"),
            }
        else:
            names = ["post_video_avg_time_watched", "post_video_complete_views_organic"]
            metrics, raw = _meta_metrics(platform, post["post_id"], names)
            average_ms = _number(metrics.get("post_video_avg_time_watched"))
            mapped = {
                "avg_watch_seconds": average_ms / 1000 if average_ms is not None else None,
                "complete_views": metrics.get("post_video_complete_views_organic"),
            }
        save_metric_snapshot(
            db_path, platform, post["post_id"], mapped,
            episode_id=post["episode_id"],
            metric_scope="lifetime_snapshot",
            raw=raw,
        )
        saved += 1
    return saved


def collect_platform_metrics(db_path, start_date=None, end_date=None):
    end_date = end_date or date.today().isoformat()
    start_date = start_date or (date.today() - timedelta(days=30)).isoformat()
    outcomes = {}
    collectors = {
        "youtube": lambda: collect_youtube_metrics(db_path, start_date, end_date),
        "tiktok": lambda: collect_tiktok_metrics(db_path),
        "instagram": lambda: collect_meta_metrics(db_path, "instagram"),
        "facebook": lambda: collect_meta_metrics(db_path, "facebook"),
    }
    for platform, collector in collectors.items():
        if not _published_posts(db_path, platform):
            outcomes[platform] = {"status": "no_published_posts", "saved": 0}
            continue
        try:
            count = collector()
            outcomes[platform] = {"status": "collected", "saved": count}
        except Exception as exc:
            outcomes[platform] = {
                "status": "unavailable",
                "error": f"{type(exc).__name__}: {exc}",
                "saved": 0,
            }
    return outcomes


def analytics_summary(db_path, start_date=None, end_date=None):
    init_analytics_schema(db_path)
    end_date = end_date or date.today().isoformat()
    start_date = start_date or (date.today() - timedelta(days=30)).isoformat()
    with closing(connect(db_path)) as db:
        rows = db.execute(
            """
            SELECT * FROM platform_metrics
            WHERE metric_date BETWEEN ? AND ?
            ORDER BY collected_at DESC, id DESC
            """,
            (start_date, end_date),
        ).fetchall()
    latest = {}
    for row in rows:
        key = (row["platform"], row["post_id"])
        if key not in latest:
            latest[key] = dict(row)
    by_platform = {}
    for item in latest.values():
        summary = by_platform.setdefault(item["platform"], {
            "posts": 0, **{field: 0.0 for field in METRIC_FIELDS},
            "metrics_available": {field: 0 for field in METRIC_FIELDS},
            "scopes": set(),
        })
        summary["posts"] += 1
        summary["scopes"].add(item["metric_scope"])
        for field in METRIC_FIELDS:
            if item[field] is not None:
                summary[field] += float(item[field])
                summary["metrics_available"][field] += 1
    for summary in by_platform.values():
        summary["scopes"] = sorted(summary["scopes"])
        views = summary["views"]
        interactions = sum(summary[field] for field in ("likes", "comments", "shares", "saves"))
        summary["interaction_rate_by_views"] = (
            round(interactions / views, 4) if views > 0 else None
        )
    return {
        "period_start": start_date,
        "period_end": end_date,
        "post_count": len(latest),
        "by_platform": by_platform,
        "note": "Metric scopes differ by platform. Lifetime snapshots and YouTube period totals must not be treated as identical daily measures.",
    }


def run_once(db_path, agent_id, analyzer=None, start_date=None, end_date=None):
    """Collect real platform data and produce an evidence-based analysis."""
    with connect(db_path) as db:
        agent = db.execute(
            "SELECT id, name, role, status FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone()
    if not agent:
        raise ValueError("Analytics Agent does not exist.")
    if agent["status"] != "active":
        raise ValueError("Paused Analytics Agents cannot execute.")
    if "analytics" not in (agent["name"] + " " + agent["role"]).lower():
        raise ValueError("This worker is restricted to Analytics Agents.")

    outcomes = collect_platform_metrics(db_path, start_date, end_date)
    summary = analytics_summary(db_path, start_date, end_date)
    if not summary["post_count"]:
        return {
            "status": "no_data",
            "collection": outcomes,
            "summary": summary,
            "message": "No confirmed platform metrics are available yet. No performance claims were generated.",
        }

    prompt = (
        "Analyse this measured TRIPPIE AI STUDIO platform performance data. "
        "Call out unavailable platforms and missing metrics. Separate facts "
        "from hypotheses. Do not recommend spending.\n\n"
        + json.dumps(summary, ensure_ascii=False, indent=2)
        + "\n\nCollection results:\n"
        + json.dumps(outcomes, ensure_ascii=False, indent=2)
    )
    analysis = (analyzer or generate_text)(
        prompt=prompt,
        system_instruction=ANALYTICS_SYSTEM,
        max_output_tokens=3500,
        temperature=0.2,
    )
    root = Path(db_path).resolve().parent.parent
    report_dir = root / "artifacts" / "analytics"
    report_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = report_dir / f"platform-analytics-{stamp}.md"
    report = (
        "# TRIPPIE AI STUDIO — Platform Analytics\n\n"
        f"**Period:** {summary['period_start']} to {summary['period_end']}\n\n"
        f"**Posts with metrics:** {summary['post_count']}\n\n"
        "## Measured summary\n\n"
        f"```json\n{json.dumps(summary, ensure_ascii=False, indent=2)}\n```\n\n"
        "## Collection status\n\n"
        f"```json\n{json.dumps(outcomes, ensure_ascii=False, indent=2)}\n```\n\n"
        "## Agent analysis\n\n"
        f"{analysis.strip()}\n"
    )
    temporary = report_path.with_suffix(".md.tmp")
    temporary.write_text(report, encoding="utf-8")
    temporary.replace(report_path)
    init_analytics_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute(
            """
            INSERT INTO analytics_reports(
                report_type, period_start, period_end, report_path, summary_json
            ) VALUES ('platform_performance', ?, ?, ?, ?)
            """,
            (
                summary["period_start"], summary["period_end"],
                str(report_path), json.dumps(summary, ensure_ascii=False),
            ),
        )
        db.commit()
    log_event(db_path, "Platform analytics report generated", str(report_path))
    return {
        "status": "completed",
        "report_path": str(report_path),
        "collection": outcomes,
        "summary": summary,
        "analysis": analysis,
    }
