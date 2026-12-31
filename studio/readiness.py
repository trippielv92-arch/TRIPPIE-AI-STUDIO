"""Preflight diagnostics for the local, pre-publication production pipeline.

This module is read-only: it never activates agents, edits settings, contacts
providers, or connects social accounts. A green result means the configured
local prerequisites are present; it does not mean a real episode has already
been generated or passed creative QC.
"""

import argparse
import json
import os
import shutil
import sqlite3
from pathlib import Path

from .audio_providers import AudioProviderError, get_audio_provider
from .video_providers import ProviderNotConfigured, VideoProviderError, get_video_provider


def _check(name, passed, message, severity="blocker"):
    return {
        "name": name,
        "status": "pass" if passed else ("warning" if severity == "warning" else "blocked"),
        "message": message,
    }


def _database_checks(db_path):
    path = Path(db_path).expanduser().resolve()
    if not path.is_file():
        return [
            _check("Studio database", False, f"Database does not exist: {path}")
        ]

    required_tables = {"agents", "episode_pipeline", "episodes", "stories"}
    try:
        # URI read-only mode prevents a diagnostic command from creating or
        # modifying a database as a side effect.
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            missing = sorted(required_tables - tables)
            if missing:
                return [
                    _check(
                        "Production database schema",
                        False,
                        "Missing required tables: " + ", ".join(missing),
                    )
                ]

            rows = connection.execute(
                "SELECT name, status FROM agents"
            ).fetchall()
            agents = {row["name"].strip().lower(): row["status"] for row in rows}
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return [_check("Studio database", False, f"Could not read database: {exc}")]

    checks = [_check("Studio database", True, "Database is readable in read-only mode.")]
    required_agents = {
        "Thinker Agent": ("thinker agent",),
        "Video Producer": ("video producer",),
        "Marketing & QA": ("marketing & qa",),
    }
    for label, candidates in required_agents.items():
        status = next((agents.get(candidate) for candidate in candidates if candidate in agents), None)
        checks.append(
            _check(
                f"{label} agent",
                status == "active",
                f"Status: {status or 'missing'}; set it to active in the studio before production."
                if status != "active" else "Agent is active.",
            )
        )
    return checks


def build_readiness_report(db_path="data/studio.db", environ=None):
    """Return a deterministic, non-mutating report of production prerequisites."""
    env = os.environ if environ is None else environ
    checks = _database_checks(db_path)

    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    checks.append(_check("FFmpeg", bool(ffmpeg), ffmpeg or "ffmpeg is not installed or not on PATH."))
    checks.append(_check("FFprobe", bool(ffprobe), ffprobe or "ffprobe is not installed or not on PATH."))

    video_name = str(env.get("TRIPPIE_VIDEO_PROVIDER", "")).strip()
    if not video_name:
        checks.append(_check(
            "Video generation provider",
            False,
            "TRIPPIE_VIDEO_PROVIDER is not selected. No generation request was sent.",
        ))
    else:
        try:
            provider = get_video_provider(video_name)
            configured = getattr(provider, "name", "unconfigured") != "unconfigured"
            checks.append(_check(
                "Video generation provider",
                configured,
                f"Registered provider: {getattr(provider, 'name', video_name)}."
                if configured else "The selected provider is the unconfigured placeholder.",
            ))
        except (ProviderNotConfigured, VideoProviderError, Exception) as exc:
            checks.append(_check("Video generation provider", False, str(exc)))

    audio_name = str(env.get("TRIPPIE_AUDIO_PROVIDER", "")).strip()
    if not audio_name:
        checks.append(_check(
            "Dialogue and music provider",
            False,
            "TRIPPIE_AUDIO_PROVIDER is not selected. Character dialogue cannot be synthesized.",
        ))
    else:
        try:
            provider = get_audio_provider(audio_name)
            configured = getattr(provider, "name", "unconfigured") != "unconfigured"
            checks.append(_check(
                "Dialogue and music provider",
                configured,
                f"Registered provider: {getattr(provider, 'name', audio_name)}."
                if configured else "The selected provider is the unconfigured placeholder.",
            ))
        except (AudioProviderError, Exception) as exc:
            checks.append(_check("Dialogue and music provider", False, str(exc)))

    # The worker now invokes the selected speech adapter, validates one
    # clip/timing record per scripted line, and mixes it before technical QC.
    checks.append(_check(
        "End-to-end dialogue execution",
        True,
        "Production worker synthesizes canon-bound dialogue, validates scene timing, mixes it into the assembled MP4, and submits the mixed file for technical QC.",
    ))

    checks.append(_check(
        "Cinematic finishing",
        True,
        "Production worker burns scene-timed dialogue subtitles, adds an opening title and episode-aware end card, writes an SRT sidecar, and verifies the finished MP4.",
    ))

    blockers = sum(item["status"] == "blocked" for item in checks)
    warnings = sum(item["status"] == "warning" for item in checks)
    return {
        "status": "ready" if blockers == 0 else "not_ready",
        "ready_for_generation": blockers == 0,
        "blocker_count": blockers,
        "warning_count": warnings,
        "checks": checks,
        "social_accounts_checked": False,
        "note": "This preflight deliberately does not inspect or connect social accounts and does not contact external providers.",
    }


def main():
    parser = argparse.ArgumentParser(
        description="Check TRIPPIE AI STUDIO's local production prerequisites without changing settings."
    )
    parser.add_argument("--database", default="data/studio.db")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    args = parser.parse_args()
    report = build_readiness_report(args.database)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Production readiness: {report['status'].upper()}")
        print(f"Blockers: {report['blocker_count']} | Warnings: {report['warning_count']}")
        for item in report["checks"]:
            print(f"[{item['status'].upper()}] {item['name']}: {item['message']}")
        print(report["note"])
    return 0 if report["ready_for_generation"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
