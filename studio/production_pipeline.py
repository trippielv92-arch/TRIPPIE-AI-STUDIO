"""Autonomous, QC-gated episode production state machine.

This module coordinates production stages but deliberately does not pretend
that video generation, creative vision analysis, marketing APIs, or social
publishing are configured. Those capabilities are supplied by replaceable
adapters in later milestones.
"""

import json
from contextlib import closing

from .db import connect

PIPELINE_STATES = {
    "ready",
    "generating",
    "qc_pending",
    "revision_requested",
    "qc_approved",
    "marketing_pending",
    "distribution_pending",
    "published",
    "blocked",
}
ACTIVE_STATES = ("generating", "qc_pending", "revision_requested")
MAX_QC_REVISIONS = 3


def _dump(value):
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def init_pipeline_schema(db_path="data/studio.db"):
    """Create the pipeline table without replacing existing studio data."""
    with closing(connect(db_path)) as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS episode_pipeline (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                episode_id INTEGER NOT NULL UNIQUE,
                state TEXT NOT NULL DEFAULT 'ready',
                generation_count INTEGER NOT NULL DEFAULT 0,
                revision_count INTEGER NOT NULL DEFAULT 0,
                generation_prompt TEXT NOT NULL DEFAULT '',
                correction_prompt TEXT NOT NULL DEFAULT '',
                media_path TEXT NOT NULL DEFAULT '',
                media_metadata_json TEXT NOT NULL DEFAULT '{}',
                qc_report_json TEXT NOT NULL DEFAULT '{}',
                marketing_package_json TEXT NOT NULL DEFAULT '{}',
                distribution_result_json TEXT NOT NULL DEFAULT '{}',
                last_error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                qc_approved_at TEXT,
                published_at TEXT,
                FOREIGN KEY(episode_id) REFERENCES episodes(id)
                    ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_episode_pipeline_state
            ON episode_pipeline(state, updated_at);
            """
        )
        db.commit()


def _ensure_episode_row(db, episode_id):
    row = db.execute(
        """
        SELECT e.*, s.master_story_reviewed, s.planned_episode_count
        FROM episodes e
        JOIN stories s ON s.id=e.story_id
        WHERE e.id=?
        """,
        (episode_id,),
    ).fetchone()
    if not row:
        raise ValueError("Episode does not exist.")
    return row


def _pipeline_row(db, episode_id):
    row = db.execute(
        "SELECT * FROM episode_pipeline WHERE episode_id=?",
        (episode_id,),
    ).fetchone()
    return dict(row) if row else None


def _decode(row):
    if not row:
        return None
    result = dict(row)
    for source, target in (
        ("media_metadata_json", "media_metadata"),
        ("qc_report_json", "qc_report"),
        ("marketing_package_json", "marketing_package"),
        ("distribution_result_json", "distribution_result"),
    ):
        result[target] = json.loads(result.pop(source))
    return result


def start_episode_generation(db_path, episode_id, generation_prompt):
    """Claim the next eligible episode or a QC-requested correction.

    Only one episode per series may be generating or waiting on QC at a time.
    Once QC approves an episode, the next episode can start even while the
    approved episode moves through marketing and distribution.
    """
    prompt = str(generation_prompt or "").strip()
    if not prompt:
        raise ValueError("A non-empty generation prompt is required.")

    init_pipeline_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        episode = _ensure_episode_row(db, episode_id)

        if not episode["script_path"]:
            raise ValueError("An episode script is required before generation.")
        if not episode["human_reviewed"]:
            raise ValueError("The episode script must be reviewed before generation.")
        if not episode["master_story_reviewed"]:
            raise ValueError("The master story must be reviewed before generation.")

        current = _pipeline_row(db, episode_id)
        if current and current["state"] not in {"ready", "revision_requested"}:
            raise ValueError(
                f"Episode cannot start generation from state '{current['state']}'."
            )

        active = db.execute(
            """
            SELECT p.episode_id, e.episode_code
            FROM episode_pipeline p
            JOIN episodes e ON e.id=p.episode_id
            WHERE e.story_id=? AND p.state IN (?, ?, ?)
              AND p.episode_id<>?
            LIMIT 1
            """,
            (
                episode["story_id"],
                *ACTIVE_STATES,
                episode_id,
            ),
        ).fetchone()
        if active:
            raise ValueError(
                f"Episode {active['episode_code']} is still generating or awaiting QC."
            )

        earlier = db.execute(
            """
            SELECT e.episode_number, p.state
            FROM episodes e
            LEFT JOIN episode_pipeline p ON p.episode_id=e.id
            WHERE e.story_id=? AND e.episode_number<?
            ORDER BY e.episode_number
            """,
            (episode["story_id"], episode["episode_number"]),
        ).fetchall()
        if any(
            not row["state"]
            or row["state"] not in {
                "qc_approved",
                "marketing_pending",
                "distribution_pending",
                "published",
            }
            for row in earlier
        ):
            raise ValueError(
                "The previous episode must pass QC before the next episode can start."
            )

        correction = current["correction_prompt"] if current else ""
        combined_prompt = prompt
        if correction:
            combined_prompt = (
                f"{prompt}\n\nQC CORRECTION REQUEST — address every item below "
                f"while preserving approved story canon and character continuity:\n"
                f"{correction}"
            )

        if current:
            db.execute(
                """
                UPDATE episode_pipeline
                SET state='generating',
                    generation_count=generation_count+1,
                    generation_prompt=?,
                    last_error='',
                    updated_at=CURRENT_TIMESTAMP
                WHERE episode_id=?
                """,
                (combined_prompt, episode_id),
            )
        else:
            db.execute(
                """
                INSERT INTO episode_pipeline(
                    episode_id, state, generation_count, generation_prompt
                ) VALUES (?, 'generating', 1, ?)
                """,
                (episode_id, combined_prompt),
            )

        db.execute(
            """
            UPDATE episodes
            SET status='producing', updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (episode_id,),
        )
        db.execute(
            """
            INSERT INTO episode_events(story_id, episode_id, event, details)
            VALUES (?, ?, 'generation_started', ?)
            """,
            (
                episode["story_id"],
                episode_id,
                "Correction generation" if correction else "Initial generation",
            ),
        )
        db.commit()

    return get_episode_pipeline(db_path, episode_id)


def submit_video_for_qc(
    db_path,
    episode_id,
    media_path,
    technical_metadata,
):
    """Submit a real, technically verified media artifact for creative QC."""
    path = str(media_path or "").strip()
    if not path:
        raise ValueError("A verified media path is required.")
    if not isinstance(technical_metadata, dict):
        raise ValueError("Technical verification metadata is required.")
    required = {"duration", "width", "height", "video_codec"}
    if not required.issubset(technical_metadata):
        raise ValueError("Technical verification metadata is incomplete.")
    if (
        float(technical_metadata.get("duration", 0)) <= 0
        or int(technical_metadata.get("width", 0)) <= 0
        or int(technical_metadata.get("height", 0)) <= 0
    ):
        raise ValueError("Technical verification did not confirm a valid video.")

    init_pipeline_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        episode = _ensure_episode_row(db, episode_id)
        current = _pipeline_row(db, episode_id)
        if not current or current["state"] != "generating":
            raise ValueError("Only a currently generating episode can be submitted to QC.")

        db.execute(
            """
            UPDATE episode_pipeline
            SET state='qc_pending', media_path=?, media_metadata_json=?,
                qc_report_json='{}', updated_at=CURRENT_TIMESTAMP
            WHERE episode_id=?
            """,
            (path, _dump(technical_metadata), episode_id),
        )
        db.execute(
            """
            INSERT INTO episode_events(story_id, episode_id, event, details)
            VALUES (?, ?, 'video_submitted_for_qc', ?)
            """,
            (episode["story_id"], episode_id, path),
        )
        db.commit()
    return get_episode_pipeline(db_path, episode_id)


def _validate_qc_report(report):
    if not isinstance(report, dict):
        raise ValueError("QC report must be an object.")
    if report.get("decision") not in {"pass", "revise"}:
        raise ValueError("QC decision must be pass or revise.")
    if not isinstance(report.get("summary"), str) or not report["summary"].strip():
        raise ValueError("QC report needs a summary.")
    checks = report.get("checks")
    issues = report.get("issues")
    if not isinstance(checks, list) or not isinstance(issues, list):
        raise ValueError("QC report needs checks and issues lists.")
    for check in checks:
        if not isinstance(check, dict) or check.get("status") not in {"pass", "fail"}:
            raise ValueError("Every QC check must have pass or fail status.")
    for issue in issues:
        if not isinstance(issue, dict) or issue.get("severity") not in {
            "critical", "major", "minor", "suggestion"
        }:
            raise ValueError("Every QC issue needs a valid severity.")

    if any(check["status"] == "fail" for check in checks) or any(
        issue["severity"] in {"critical", "major"} for issue in issues
    ):
        report = dict(report)
        report["decision"] = "revise"
    return report


def _correction_instructions(report):
    lines = [
        "The Quality Control Agent rejected this episode. Correct the following "
        "specific findings, preserve the approved script and character continuity, "
        "then regenerate and resubmit the complete episode:",
        "",
        f"QC summary: {report['summary']}",
    ]
    for index, issue in enumerate(report["issues"], start=1):
        lines.extend(
            [
                f"{index}. [{issue['severity'].upper()}] "
                f"{issue.get('description', 'Unspecified issue')}",
                f"   Required correction: {issue.get('suggested_fix', 'Resolve the issue and recheck.')}",
            ]
        )
    failed = [
        check for check in report["checks"] if check["status"] == "fail"
    ]
    for check in failed:
        lines.append(
            f"- Failed check: {check.get('criterion', 'Unnamed check')}. "
            f"Evidence: {check.get('evidence', 'No evidence supplied.')}"
        )
    return "\n".join(lines)


def record_qc_result(db_path, episode_id, report):
    """Record QC; rejection creates a correction job, approval unlocks next episode."""
    report = _validate_qc_report(report)
    init_pipeline_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        episode = _ensure_episode_row(db, episode_id)
        current = _pipeline_row(db, episode_id)
        if not current or current["state"] != "qc_pending":
            raise ValueError("The episode is not waiting for a QC decision.")

        if report["decision"] == "pass":
            report = dict(report)
            report["decision"] = "pass"
            report["automated_qc"] = True
            report["human_video_review_required"] = False
            db.execute(
                """
                UPDATE episode_pipeline
                SET state='marketing_pending', qc_report_json=?,
                    correction_prompt='', qc_approved_at=CURRENT_TIMESTAMP,
                    updated_at=CURRENT_TIMESTAMP
                WHERE episode_id=?
                """,
                (_dump(report), episode_id),
            )
            db.execute(
                """
                UPDATE episodes
                SET status='qa_passed', updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (episode_id,),
            )
            event = "video_qc_approved"
            details = report["summary"]
            next_action = "marketing"
            correction_prompt = ""
        else:
            correction_prompt = _correction_instructions(report)
            next_revision = current["revision_count"] + 1
            blocked = next_revision >= MAX_QC_REVISIONS
            state = "blocked" if blocked else "revision_requested"
            report = dict(report)
            report["decision"] = "revise"
            report["automated_qc"] = True
            report["human_video_review_required"] = False
            report["revision_number"] = next_revision
            report["escalated_to_owner"] = blocked
            db.execute(
                """
                UPDATE episode_pipeline
                SET state=?, revision_count=?, correction_prompt=?,
                    qc_report_json=?, last_error=?, updated_at=CURRENT_TIMESTAMP
                WHERE episode_id=?
                """,
                (
                    state,
                    next_revision,
                    correction_prompt,
                    _dump(report),
                    "QC correction limit reached" if blocked else "",
                    episode_id,
                ),
            )
            db.execute(
                """
                UPDATE episodes
                SET status=?, updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                ("held" if blocked else "qa_rejected", episode_id),
            )
            event = "video_qc_escalated" if blocked else "video_qc_rejected"
            details = correction_prompt
            next_action = "owner_intervention" if blocked else "generator_correction"

        db.execute(
            """
            INSERT INTO episode_events(story_id, episode_id, event, details)
            VALUES (?, ?, ?, ?)
            """,
            (episode["story_id"], episode_id, event, details),
        )
        db.commit()

    return {
        "pipeline": get_episode_pipeline(db_path, episode_id),
        "next_action": next_action,
        "correction_prompt": correction_prompt,
    }


def save_marketing_package(db_path, episode_id, package):
    """Move a QC-approved episode into the distribution hand-off queue."""
    if not isinstance(package, dict) or not package:
        raise ValueError("A non-empty marketing package is required.")
    init_pipeline_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        episode = _ensure_episode_row(db, episode_id)
        current = _pipeline_row(db, episode_id)
        if not current or current["state"] != "marketing_pending":
            raise ValueError("Marketing can only process a QC-approved episode.")
        db.execute(
            """
            UPDATE episode_pipeline
            SET state='distribution_pending', marketing_package_json=?,
                updated_at=CURRENT_TIMESTAMP
            WHERE episode_id=?
            """,
            (_dump(package), episode_id),
        )
        db.execute(
            """
            INSERT INTO episode_events(story_id, episode_id, event, details)
            VALUES (?, ?, 'marketing_package_ready', ?)
            """,
            (episode["story_id"], episode_id, "Platform metadata prepared."),
        )
        db.commit()
    return get_episode_pipeline(db_path, episode_id)


def record_distribution_result(db_path, episode_id, platform_results):
    """Record confirmed platform publication results; never infer success."""
    if not isinstance(platform_results, dict) or not platform_results:
        raise ValueError("At least one confirmed platform result is required.")
    for platform, result in platform_results.items():
        if not isinstance(platform, str) or not platform.strip():
            raise ValueError("Platform names must be non-empty.")
        if not isinstance(result, dict) or not (
            result.get("url") or result.get("post_id")
        ):
            raise ValueError(
                f"{platform} needs a confirmed post URL or platform post ID."
            )

    init_pipeline_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        episode = _ensure_episode_row(db, episode_id)
        current = _pipeline_row(db, episode_id)
        if not current or current["state"] != "distribution_pending":
            raise ValueError("Only marketing-ready episodes can be marked published.")
        db.execute(
            """
            UPDATE episode_pipeline
            SET state='published', distribution_result_json=?,
                published_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP
            WHERE episode_id=?
            """,
            (_dump(platform_results), episode_id),
        )
        db.execute(
            """
            UPDATE episodes SET status='produced',
                updated_at=CURRENT_TIMESTAMP WHERE id=?
            """,
            (episode_id,),
        )
        db.execute(
            """
            INSERT INTO episode_events(story_id, episode_id, event, details)
            VALUES (?, ?, 'episode_published', ?)
            """,
            (episode["story_id"], episode_id, _dump(platform_results)),
        )
        db.commit()
    return get_episode_pipeline(db_path, episode_id)


def get_episode_pipeline(db_path, episode_id):
    init_pipeline_schema(db_path)
    with closing(connect(db_path)) as db:
        row = db.execute(
            """
            SELECT p.*, e.episode_code, e.episode_number, e.title,
                   e.story_id, s.title AS story_title
            FROM episode_pipeline p
            JOIN episodes e ON e.id=p.episode_id
            JOIN stories s ON s.id=e.story_id
            WHERE p.episode_id=?
            """,
            (episode_id,),
        ).fetchone()
    return _decode(row)


def build_episode_report(db_path, episode_id):
    """Build a truthful owner-facing report with a preview path and evidence."""
    pipeline = get_episode_pipeline(db_path, episode_id)
    if not pipeline:
        raise ValueError("Episode has no production pipeline record.")
    report = {
        "episode_code": pipeline["episode_code"],
        "episode_title": pipeline["title"],
        "story_title": pipeline["story_title"],
        "status": pipeline["state"],
        "preview_path": pipeline["media_path"] or None,
        "qc_decision": pipeline["qc_report"].get("decision"),
        "qc_summary": pipeline["qc_report"].get("summary", ""),
        "qc_revision_count": pipeline["revision_count"],
        "published_platforms": pipeline["distribution_result"],
        "published_at": pipeline["published_at"],
        "owner_action_required": pipeline["state"] == "blocked",
    }
    return report
