"""Long-running local background supervisor for the studio agents.

Run with: python -m studio.worker_service
The supervisor never activates agents or connects providers. It only runs
workers whose agent records are already active.
"""

import argparse
import logging
import os
import signal
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import connect, log_event
from .reporting_worker import init_reporting_schema, process_notification_once


LOG = logging.getLogger("trippie.worker")


class WorkerAlreadyRunning(RuntimeError):
    """Raised when another supervisor already owns the database lock."""


class WorkerProcessLock:
    """Portable non-blocking OS file lock released automatically on exit."""

    def __init__(self, path):
        self.path = Path(path)
        self.handle = None
        self._backend = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        self.handle.seek(0)
        if os.name == "nt":
            import msvcrt
            if self.handle.read(1) == b"":
                self.handle.write(b"0")
                self.handle.flush()
            self.handle.seek(0)
            try:
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                self.handle.close()
                self.handle = None
                raise WorkerAlreadyRunning(
                    f"Another TRIPPIE supervisor holds {self.path}."
                ) from exc
            self._backend = msvcrt
        else:
            import fcntl
            try:
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                self.handle.close()
                self.handle = None
                raise WorkerAlreadyRunning(
                    f"Another TRIPPIE supervisor holds {self.path}."
                ) from exc
            self._backend = fcntl
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(f"{os.getpid()}\\n".encode("ascii"))
        self.handle.flush()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.handle is None:
            return False
        try:
            self.handle.seek(0)
            if os.name == "nt":
                self._backend.locking(self.handle.fileno(), self._backend.LK_UNLCK, 1)
            else:
                self._backend.flock(self.handle.fileno(), self._backend.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None
        return False


def worker_lock_path(db_path):
    database = Path(db_path).expanduser().resolve()
    return database.with_name(database.name + ".worker.lock")


def init_supervisor_schema(db_path):
    init_reporting_schema(db_path)
    with connect(db_path) as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS worker_checkpoints (
                worker_name TEXT PRIMARY KEY,
                last_run TEXT NOT NULL,
                last_status TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT ''
            )
            """
        )
        db.commit()


def _agent(db_path, name_fragment):
    with connect(db_path) as db:
        row = db.execute(
            """
            SELECT id, name, role, status FROM agents
            WHERE lower(name) LIKE ? OR lower(role) LIKE ?
            ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (f"%{name_fragment.lower()}%", f"%{name_fragment.lower()}%"),
        ).fetchone()
    return dict(row) if row else None


def _due(db_path, worker_name, interval_seconds):
    with connect(db_path) as db:
        row = db.execute(
            "SELECT last_run FROM worker_checkpoints WHERE worker_name=?",
            (worker_name,),
        ).fetchone()
    if not row:
        return True
    try:
        last = datetime.fromisoformat(row["last_run"])
    except ValueError:
        return True
    return (datetime.now(timezone.utc) - last).total_seconds() >= interval_seconds


def _checkpoint(db_path, worker_name, status, error=""):
    with connect(db_path) as db:
        db.execute(
            """
            INSERT INTO worker_checkpoints(worker_name, last_run, last_status, last_error)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(worker_name) DO UPDATE SET
                last_run=excluded.last_run,
                last_status=excluded.last_status,
                last_error=excluded.last_error
            """,
            (
                worker_name,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                status,
                str(error)[:2000],
            ),
        )
        db.commit()


def _run_guarded(db_path, worker_name, function):
    try:
        result = function()
        status = result.get("status", "completed") if isinstance(result, dict) else "completed"
        _checkpoint(db_path, worker_name, status)
        LOG.info("%s: %s", worker_name, result)
        return result
    except Exception as exc:
        _checkpoint(db_path, worker_name, "error", f"{type(exc).__name__}: {exc}")
        LOG.exception("%s failed", worker_name)
        try:
            log_event(
                db_path,
                "Background worker failed",
                f"{worker_name}: {type(exc).__name__}: {exc}",
            )
        except Exception:
            LOG.exception("Could not write worker failure to activity log")
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def run_cycle(db_path, analytics_interval=86400, report_interval=86400):
    """Run one bounded cycle; safe to call repeatedly from a supervisor."""
    init_supervisor_schema(db_path)
    results = {}

    # Process notifications first so existing owner alerts are not delayed.
    for _ in range(10):
        result = process_notification_once(db_path)
        if result.get("status") == "idle":
            break
        results.setdefault("notifications", []).append(result)

    # Thinker owns both resumable series planning and ordinary creative tasks.
    thinker_agent = _agent(db_path, "thinker")
    if thinker_agent and thinker_agent["status"] == "active":
        from .series_worker import run_once as run_series_planning
        results["series_planning"] = _run_guarded(
            db_path, "series_planning",
            lambda: run_series_planning(db_path, thinker_agent["id"]),
        )
        from .agent_worker import run_once as run_creative_task
        results["creative_tasks"] = _run_guarded(
            db_path, "creative_tasks",
            lambda: run_creative_task(db_path, thinker_agent["id"]),
        )

    # Video generation runs only when the owner selects an installed provider.
    # An active Video Producer with no provider configured remains safely idle.
    producer_agent = _agent(db_path, "video producer")
    provider_name = os.environ.get("TRIPPIE_VIDEO_PROVIDER", "").strip()
    audio_provider_name = os.environ.get("TRIPPIE_AUDIO_PROVIDER", "").strip()
    if producer_agent and producer_agent["status"] == "active" and provider_name:
        from .video_providers import UnconfiguredVideoProvider, get_video_provider
        try:
            selected_provider = get_video_provider(provider_name)
        except Exception as exc:
            results["generation"] = {
                "status": "blocked",
                "message": f"Video provider '{provider_name}' could not be loaded: {exc}",
            }
        else:
            if not isinstance(selected_provider, UnconfiguredVideoProvider):
                if not audio_provider_name:
                    results["generation"] = {
                        "status": "blocked",
                        "message": (
                            "TRIPPIE_AUDIO_PROVIDER is not selected. Video generation "
                            "is held so an episode cannot be produced without dialogue."
                        ),
                    }
                else:
                    if os.environ.get("TRIPPIE_AUTONOMOUS_PRODUCTION", "").strip().lower() in {
                        "1", "true", "yes", "on"
                    }:
                        from .autonomous_production import run_once as run_autonomous_production
                        results["autonomous_production"] = _run_guarded(
                            db_path, "autonomous_production",
                            lambda: run_autonomous_production(
                                db_path,
                                thinker_agent_id=thinker_agent["id"] if thinker_agent else 2,
                                video_provider_name=provider_name,
                                audio_provider_name=audio_provider_name,
                            ),
                        )
                    with connect(db_path) as db:
                        row = db.execute(
                            "SELECT 1 FROM episode_pipeline WHERE state='generating' LIMIT 1"
                        ).fetchone()
                    if row:
                        from .production_worker import run_once as run_generation
                        results["generation"] = _run_guarded(
                            db_path, "video_generation",
                            lambda: run_generation(
                                db_path,
                                producer_agent["id"],
                                provider_name,
                                audio_provider_name=audio_provider_name,
                            ),
                        )

    # Independent QC gate. The active QA/Marketing & QA agent is required.
    qa_agent = _agent(db_path, "quality")
    if qa_agent and qa_agent["status"] == "active":
        with connect(db_path) as db:
            row = db.execute(
                "SELECT episode_id FROM episode_pipeline WHERE state='qc_pending' "
                "ORDER BY updated_at, episode_id LIMIT 1"
            ).fetchone()
        if row:
            from .video_qc_worker import run_once as run_qc
            results["qc"] = _run_guarded(
                db_path, "video_qc",
                lambda: run_qc(db_path, qa_agent["id"], row["episode_id"]),
            )

    # Marketing only receives episodes already passed by QC.
    marketing_agent = _agent(db_path, "marketing")
    if marketing_agent and marketing_agent["status"] == "active":
        with connect(db_path) as db:
            row = db.execute(
                "SELECT episode_id FROM episode_pipeline WHERE state='marketing_pending' "
                "ORDER BY updated_at, episode_id LIMIT 1"
            ).fetchone()
        if row:
            from .marketing_worker import generate_marketing_package
            results["marketing"] = _run_guarded(
                db_path, "marketing",
                lambda: generate_marketing_package(db_path, row["episode_id"]),
            )

    # Distribution is strictly gated by a QC-approved marketing package.
    distribution_agent = _agent(db_path, "distribution")
    if distribution_agent and distribution_agent["status"] == "active":
        from .social_publishing_worker import run_once as run_distribution
        results["distribution"] = _run_guarded(
            db_path, "distribution",
            lambda: run_distribution(db_path, distribution_agent["id"]),
        )

    analytics_agent = _agent(db_path, "analytics")
    if (
        analytics_agent and analytics_agent["status"] == "active"
        and _due(db_path, "analytics", analytics_interval)
    ):
        from .analytics_worker import run_once as run_analytics
        results["analytics"] = _run_guarded(
            db_path, "analytics",
            lambda: run_analytics(db_path, analytics_agent["id"]),
        )

    report_agent = _agent(db_path, "communications")
    if (
        report_agent and report_agent["status"] == "active"
        and _due(db_path, "daily_report", report_interval)
    ):
        from .reporting_worker import run_once as run_report
        results["report"] = _run_guarded(
            db_path, "daily_report",
            lambda: run_report(db_path, report_agent["id"], "daily"),
        )

    # Deliver notifications created during this cycle.
    for _ in range(10):
        result = process_notification_once(db_path)
        if result.get("status") == "idle":
            break
        results.setdefault("notifications", []).append(result)
    return results


def serve(db_path, poll_seconds=20):
    stop = {"requested": False}

    def request_stop(_signum, _frame):
        stop["requested"] = True

    with WorkerProcessLock(worker_lock_path(db_path)):
        signal.signal(signal.SIGINT, request_stop)
        signal.signal(signal.SIGTERM, request_stop)
        init_supervisor_schema(db_path)
        LOG.info("TRIPPIE AI STUDIO background supervisor started for %s", db_path)
        while not stop["requested"]:
            try:
                run_cycle(db_path)
            except Exception as exc:
                LOG.exception("Supervisor cycle failed; the service will retry after its poll interval")
                try:
                    _checkpoint(
                        db_path, "supervisor_cycle", "error",
                        f"{type(exc).__name__}: {exc}",
                    )
                    log_event(
                        db_path,
                        "Supervisor cycle failed",
                        f"{type(exc).__name__}: {exc}",
                    )
                except Exception:
                    LOG.exception("Could not persist supervisor cycle failure")
            for _ in range(poll_seconds):
                if stop["requested"]:
                    break
                time.sleep(1)
        LOG.info("TRIPPIE AI STUDIO background supervisor stopped.")


def main():
    parser = argparse.ArgumentParser(description="Run the local TRIPPIE AI STUDIO background supervisor.")
    parser.add_argument("--database", default="data/studio.db")
    parser.add_argument("--poll-seconds", type=int, default=20)
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit.")
    args = parser.parse_args()
    if not 5 <= args.poll_seconds <= 3600:
        parser.error("--poll-seconds must be between 5 and 3600.")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    db_path = str(Path(args.database).resolve())
    try:
        if args.once:
            with WorkerProcessLock(worker_lock_path(db_path)):
                print(run_cycle(db_path))
        else:
            serve(db_path, args.poll_seconds)
    except WorkerAlreadyRunning as exc:
        parser.exit(2, f"Supervisor not started: {exc}\\n")


if __name__ == "__main__":
    main()
