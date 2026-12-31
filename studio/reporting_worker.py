"""Owner reporting and notification delivery for TRIPPIE AI STUDIO."""

import json
import smtplib
import subprocess
from contextlib import closing
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

import keyring

from .db import connect, log_event

SERVICE = "TRIPPIE_AI_STUDIO"
NOTIFICATION_KEYS = {
    "smtp_host", "smtp_port", "smtp_username", "smtp_password",
    "smtp_from", "smtp_to", "webhook_url", "webhook_token",
}


def _secret(name):
    try:
        return keyring.get_password(SERVICE, f"notification:{name}")
    except Exception:
        # Headless Linux environments may have no unlocked Secret Service.
        # The in-app inbox remains usable without an OS notification backend.
        return None


def notification_channels():
    email_ready = all(_secret(name) for name in (
        "smtp_host", "smtp_port", "smtp_from", "smtp_to"
    ))
    webhook = _secret("webhook_url") or ""
    webhook_ready = urlsplit(webhook).scheme == "https" and bool(urlsplit(webhook).hostname)
    return {
        "inbox": True,
        "desktop": bool(__import__("shutil").which("notify-send")),
        "email": email_ready,
        "webhook": webhook_ready,
    }


def init_reporting_schema(db_path):
    with closing(connect(db_path)) as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS owner_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_type TEXT NOT NULL,
                report_date TEXT NOT NULL,
                title TEXT NOT NULL,
                report_path TEXT NOT NULL,
                summary_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_id INTEGER,
                channel TEXT NOT NULL,
                recipient TEXT NOT NULL DEFAULT '',
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TEXT,
                read_at TEXT,
                FOREIGN KEY(report_id) REFERENCES owner_reports(id) ON DELETE SET NULL
            );
            CREATE INDEX IF NOT EXISTS idx_notifications_queue
            ON notifications(status, created_at);
            """
        )
        db.commit()


def _collect_report_data(db_path):
    with closing(connect(db_path)) as db:
        agents = [
            dict(row) for row in db.execute(
                "SELECT name, role, status FROM agents ORDER BY id"
            ).fetchall()
        ]
        activity = [
            dict(row) for row in db.execute(
                "SELECT event, details, created_at FROM activity ORDER BY id DESC LIMIT 12"
            ).fetchall()
        ]
        try:
            episodes = [
                dict(row) for row in db.execute(
                    """
                    SELECT e.episode_code, e.title AS episode_title,
                           s.title AS series_title, p.state, p.revision_count,
                           p.media_path, p.qc_report_json,
                           p.distribution_result_json, p.updated_at
                    FROM episode_pipeline p
                    JOIN episodes e ON e.id=p.episode_id
                    JOIN stories s ON s.id=e.story_id
                    ORDER BY p.updated_at DESC LIMIT 30
                    """
                ).fetchall()
            ]
        except Exception:
            episodes = []
        try:
            jobs = [
                dict(row) for row in db.execute(
                    """
                    SELECT platform, status, COUNT(*) AS count
                    FROM distribution_jobs GROUP BY platform, status
                    ORDER BY platform, status
                    """
                ).fetchall()
            ]
            distribution_details = [
                dict(row) for row in db.execute(
                    """
                    SELECT j.episode_id, e.episode_code, j.platform, j.status,
                           j.remote_id, j.result_json, j.error
                    FROM distribution_jobs j
                    JOIN episodes e ON e.id=j.episode_id
                    ORDER BY j.episode_id DESC, j.platform
                    LIMIT 100
                    """
                ).fetchall()
            ]
        except Exception:
            jobs = []
            distribution_details = []
        try:
            metrics_count = db.execute(
                "SELECT COUNT(*) FROM platform_metrics"
            ).fetchone()[0]
        except Exception:
            metrics_count = 0
        try:
            latest_analytics = db.execute(
                "SELECT id, report_path, period_start, period_end, created_at "
                "FROM analytics_reports ORDER BY id DESC LIMIT 1"
            ).fetchone()
            latest_analytics = dict(latest_analytics) if latest_analytics else None
        except Exception:
            latest_analytics = None

    for episode in episodes:
        for source, target in (
            ("qc_report_json", "qc_report"),
            ("distribution_result_json", "distribution_result"),
        ):
            try:
                episode[target] = json.loads(episode.pop(source) or "{}")
            except (ValueError, TypeError):
                episode[target] = {}
    for item in distribution_details:
        try:
            item["result"] = json.loads(item.pop("result_json") or "{}")
        except (ValueError, TypeError):
            item["result"] = {}
    return {
        "agents": agents,
        "activity": activity,
        "episodes": episodes,
        "distribution_jobs": jobs,
        "distribution_details": distribution_details,
        "metric_snapshot_count": metrics_count,
        "latest_analytics_report": latest_analytics,
    }


def _markdown_report(report_type, data):
    counts = {}
    for episode in data["episodes"]:
        counts[episode["state"]] = counts.get(episode["state"], 0) + 1
    lines = [
        f"# TRIPPIE AI STUDIO — {report_type.title()} Owner Report",
        "",
        f"**Generated:** {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        "",
        "## Executive status",
        "",
        f"- Episodes with pipeline records: **{len(data['episodes'])}**",
        f"- Platform metric snapshots stored: **{data['metric_snapshot_count']}**",
        f"- Latest analytics report: **{data['latest_analytics_report']['report_path'] if data['latest_analytics_report'] else 'Not available'}**",
        "",
        "### Production states",
        "",
    ]
    if counts:
        for state, count in sorted(counts.items()):
            lines.append(f"- {state.replace('_', ' ').title()}: {count}")
    else:
        lines.append("- No episodes have entered the production pipeline.")
    lines.extend(["", "## Episode reports", ""])
    if not data["episodes"]:
        lines.append("No episode production records yet.")
    else:
        for episode in data["episodes"]:
            qc = episode.get("qc_report") or {}
            distribution = episode.get("distribution_result") or {}
            lines.extend([
                f"### {episode['series_title']} — {episode['episode_code']}: {episode['episode_title']}",
                "",
                f"- **Status:** {episode['state']}",
                f"- **QC decision:** {qc.get('decision', 'Not completed')}",
                f"- **QC summary:** {qc.get('summary', 'No QC report recorded.')}",
                f"- **QC correction attempts:** {episode['revision_count']}",
                f"- **Preview path:** {episode['media_path'] or 'Not generated'}",
                f"- **Confirmed platforms:** {', '.join(sorted(distribution)) if distribution else 'Not published'}",
                "",
            ])
            for platform, result in distribution.items():
                url = result.get("url") if isinstance(result, dict) else None
                post_id = result.get("post_id") if isinstance(result, dict) else None
                lines.append(f"  - {platform}: {url or post_id or 'Published; no URL returned'}")
            lines.append("")
    lines.extend(["## Distribution queue", ""])
    if data["distribution_jobs"]:
        for item in data["distribution_jobs"]:
            lines.append(f"- {item['platform']}: {item['status']} — {item['count']}")
    else:
        lines.append("No distribution jobs recorded.")
    lines.extend(["", "## Platform publication details", ""])
    if data["distribution_details"]:
        for item in data["distribution_details"]:
            result = item.get("result") or {}
            url = result.get("url")
            post_id = result.get("post_id") or item.get("remote_id")
            error = item.get("error")
            detail = url or (f"post ID {post_id}" if post_id else "")
            if error:
                detail = f"{detail} — {error}" if detail else error
            lines.append(
                f"- {item['episode_code']} · {item['platform']}: "
                f"**{item['status']}**{(' — ' + detail) if detail else ''}"
            )
    else:
        lines.append("No platform publication attempts recorded.")
    lines.extend(["", "## Agent status", ""])
    for agent in data["agents"]:
        lines.append(f"- {agent['name']} ({agent['role']}): **{agent['status']}**")
    lines.extend(["", "## Recent activity", ""])
    if data["activity"]:
        for item in data["activity"]:
            lines.append(f"- {item['created_at']} — **{item['event']}**: {item['details']}")
    else:
        lines.append("No activity recorded.")
    lines.extend([
        "",
        "## Important limitations",
        "",
        "- Preview paths refer to local files and are not public links.",
        "- Platform analytics may be unavailable when OAuth scopes or account permissions are missing.",
        "- A blocked platform job is not reported as published.",
        "- The report does not certify child safety or guarantee platform reach.",
        "",
    ])
    return "\n".join(lines)


def enqueue_notification(db_path, channel, subject, body, report_id=None, recipient=""):
    if channel not in {"inbox", "desktop", "email", "webhook"}:
        raise ValueError("Unsupported notification channel.")
    init_reporting_schema(db_path)
    with closing(connect(db_path)) as db:
        cursor = db.execute(
            """
            INSERT INTO notifications(report_id, channel, recipient, subject, body)
            VALUES (?, ?, ?, ?, ?)
            """,
            (report_id, channel, recipient, subject[:200], body[:10000]),
        )
        db.commit()
        return cursor.lastrowid


def create_owner_report(db_path, report_type="daily"):
    if report_type not in {"daily", "weekly", "production_event"}:
        raise ValueError("Unsupported owner report type.")
    init_reporting_schema(db_path)
    data = _collect_report_data(db_path)
    today = date.today().isoformat()
    root = Path(db_path).resolve().parent.parent
    directory = root / "artifacts" / "reports"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = directory / f"{report_type}-owner-report-{stamp}.md"
    content = _markdown_report(report_type, data)
    temporary = path.with_suffix(".md.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
    with closing(connect(db_path)) as db:
        cursor = db.execute(
            """
            INSERT INTO owner_reports(report_type, report_date, title, report_path, summary_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                report_type, today, f"{report_type.title()} owner report",
                str(path), json.dumps(data, ensure_ascii=False),
            ),
        )
        report_id = cursor.lastrowid
        db.commit()

    pending_jobs = sum(
        item["count"] for item in data["distribution_jobs"]
        if item["status"] in {"blocked", "failed", "queued", "processing"}
    )
    subject = f"TRIPPIE AI STUDIO — {report_type.title()} report"
    message = (
        f"Your {report_type} studio report is ready.\n"
        f"Episodes in pipeline: {len(data['episodes'])}.\n"
        f"Platform metric snapshots: {data['metric_snapshot_count']}.\n"
        f"Outstanding distribution jobs: {pending_jobs}.\n"
        f"Local report: {path}"
    )
    enqueue_notification(db_path, "inbox", subject, message, report_id)
    channels = notification_channels()
    if channels["desktop"]:
        enqueue_notification(db_path, "desktop", subject, message, report_id)
    if channels["email"]:
        enqueue_notification(
            db_path, "email", subject, message, report_id,
            recipient=_secret("smtp_to") or "",
        )
    if channels["webhook"]:
        enqueue_notification(db_path, "webhook", subject, message, report_id)
    log_event(db_path, "Owner report generated", str(path))
    return {
        "report_id": report_id,
        "report_path": str(path),
        "notification_channels_queued": [
            channel for channel, enabled in channels.items() if enabled
        ] + ["inbox"],
        "data": data,
    }


def list_owner_reports(db_path, limit=50):
    init_reporting_schema(db_path)
    with closing(connect(db_path)) as db:
        rows = db.execute(
            "SELECT * FROM owner_reports ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def list_notifications(db_path, unread_only=False, limit=100):
    init_reporting_schema(db_path)
    with closing(connect(db_path)) as db:
        if unread_only:
            rows = db.execute(
                "SELECT * FROM notifications WHERE read_at IS NULL ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM notifications ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    return [dict(row) for row in rows]


def mark_notification_read(db_path, notification_id):
    init_reporting_schema(db_path)
    with closing(connect(db_path)) as db:
        cursor = db.execute(
            "UPDATE notifications SET read_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND read_at IS NULL",
            (notification_id,),
        )
        db.commit()
    return cursor.rowcount == 1


def _send_desktop(subject, body):
    if not __import__("shutil").which("notify-send"):
        raise RuntimeError("notify-send is not installed.")
    result = subprocess.run(
        ["notify-send", "-a", "TRIPPIE AI STUDIO", subject, body[:1500]],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("Desktop notification command failed.")


def _send_email(recipient, subject, body):
    host = _secret("smtp_host")
    port = int(_secret("smtp_port") or "587")
    sender = _secret("smtp_from")
    username = _secret("smtp_username")
    password = _secret("smtp_password")
    recipient = recipient or _secret("smtp_to")
    if not host or not sender or not recipient:
        raise RuntimeError("SMTP host, sender and recipient must be configured.")
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as server:
            if username and password:
                server.login(username, password)
            server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls()
            if username and password:
                server.login(username, password)
            server.send_message(message)


def _send_webhook(subject, body):
    url = _secret("webhook_url")
    parsed = urlsplit(url or "")
    if parsed.scheme != "https" or not parsed.hostname:
        raise RuntimeError("Webhook must be a valid HTTPS URL.")
    payload = json.dumps({
        "application": "TRIPPIE_AI_STUDIO",
        "subject": subject,
        "message": body,
    }).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    token = _secret("webhook_token")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=payload, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=20) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(f"Webhook returned HTTP {response.status}.")
    except (HTTPError, URLError, TimeoutError) as exc:
        raise RuntimeError(f"Webhook delivery failed: {type(exc).__name__}") from exc


def process_notification_once(db_path):
    init_reporting_schema(db_path)
    with closing(connect(db_path)) as db:
        row = db.execute(
            """
            SELECT * FROM notifications
            WHERE status='pending' AND attempts<max_attempts
            ORDER BY id LIMIT 1
            """
        ).fetchone()
    if not row:
        return {"status": "idle"}
    item = dict(row)
    try:
        if item["channel"] == "inbox":
            pass
        elif item["channel"] == "desktop":
            _send_desktop(item["subject"], item["body"])
        elif item["channel"] == "email":
            _send_email(item["recipient"], item["subject"], item["body"])
        elif item["channel"] == "webhook":
            _send_webhook(item["subject"], item["body"])
        else:
            raise ValueError("Unknown notification channel.")
        status = "sent"
        error = ""
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        status = "blocked" if "not configured" in str(exc).lower() or "not installed" in str(exc).lower() else "pending"
    with closing(connect(db_path)) as db:
        attempts = item["attempts"] + 1
        if status == "pending" and attempts >= item["max_attempts"]:
            status = "failed"
        db.execute(
            """
            UPDATE notifications
            SET status=?, attempts=?, last_error=?,
                sent_at=CASE WHEN ?='sent' THEN CURRENT_TIMESTAMP ELSE sent_at END
            WHERE id=?
            """,
            (status, attempts, error[:2000], status, item["id"]),
        )
        db.commit()
    return {"status": status, "notification_id": item["id"], "channel": item["channel"], "error": error}


def run_once(db_path, agent_id, report_type="daily"):
    """Generate owner report only through an active Communications/Report Agent."""
    with connect(db_path) as db:
        agent = db.execute(
            "SELECT id, name, role, status FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone()
    if not agent:
        raise ValueError("Report Agent does not exist.")
    if agent["status"] != "active":
        raise ValueError("Paused Report Agents cannot execute.")
    if not any(word in (agent["name"] + " " + agent["role"]).lower()
               for word in ("communication", "report")):
        raise ValueError("This worker is restricted to Communications/Report Agents.")
    return create_owner_report(db_path, report_type=report_type)
