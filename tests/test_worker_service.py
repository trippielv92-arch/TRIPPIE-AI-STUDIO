"""Tests for the background worker supervisor."""

import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import connect, init_db
from studio.production_pipeline import init_pipeline_schema
from studio.worker_service import (
    WorkerAlreadyRunning,
    WorkerProcessLock,
    init_supervisor_schema,
    run_cycle,
    serve,
    worker_lock_path,
)


class WorkerServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)
        init_supervisor_schema(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_supervisor_does_not_activate_paused_distribution_or_analytics_agents(self):
        with connect(self.db_path) as db:
            db.execute("UPDATE agents SET status='paused' WHERE name='Distribution Manager'")
            db.execute("UPDATE agents SET status='paused' WHERE name='Analytics Agent'")
            db.commit()
        results = run_cycle(
            self.db_path,
            analytics_interval=86400,
            report_interval=86400,
        )
        self.assertNotIn("distribution", results)
        self.assertNotIn("analytics", results)
        with connect(self.db_path) as db:
            statuses = {
                row["name"]: row["status"]
                for row in db.execute(
                    "SELECT name, status FROM agents"
                ).fetchall()
            }
        self.assertEqual(statuses["Distribution Manager"], "paused")
        self.assertEqual(statuses["Analytics Agent"], "paused")

    def test_daily_report_runs_once_per_interval(self):
        first = run_cycle(self.db_path, report_interval=86400)
        second = run_cycle(self.db_path, report_interval=86400)
        self.assertIn("report", first)
        self.assertNotIn("report", second)
        with connect(self.db_path) as db:
            reports = db.execute("SELECT COUNT(*) FROM owner_reports").fetchone()[0]
        self.assertEqual(reports, 1)

    @patch("studio.agent_worker.run_once", return_value={"status": "idle"})
    @patch("studio.series_worker.run_once", return_value={"status": "idle"})
    def test_supervisor_runs_active_thinker_workers(self, series_worker, creative_worker):
        results = run_cycle(
            self.db_path, analytics_interval=86400, report_interval=86400
        )
        self.assertIn("series_planning", results)
        self.assertIn("creative_tasks", results)
        series_worker.assert_called_once()
        creative_worker.assert_called_once()

    def test_active_video_producer_waits_until_provider_is_selected(self):
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Video Producer'"
            )
            db.commit()
        with patch.dict("os.environ", {"TRIPPIE_VIDEO_PROVIDER": ""}):
            results = run_cycle(
                self.db_path, analytics_interval=86400, report_interval=86400
            )
        self.assertNotIn("generation", results)
        with connect(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM agents WHERE name='Video Producer'"
            ).fetchone()["status"]
        self.assertEqual(status, "active")

    def test_supervisor_holds_video_when_audio_provider_is_missing(self):
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Video Producer'"
            )
            db.commit()
        with patch.dict(
            "os.environ",
            {"TRIPPIE_VIDEO_PROVIDER": "mock-video", "TRIPPIE_AUDIO_PROVIDER": ""},
        ), patch(
            "studio.video_providers.get_video_provider", return_value=object()
        ), patch("studio.production_worker.run_once") as generate:
            results = run_cycle(
                self.db_path, analytics_interval=86400, report_interval=86400
            )
        self.assertEqual(results["generation"]["status"], "blocked")
        self.assertIn("cannot be produced without dialogue", results["generation"]["message"])
        generate.assert_not_called()

    def test_supervisor_runs_autonomous_scheduler_only_after_explicit_opt_in(self):
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Video Producer'"
            )
            db.commit()
        init_pipeline_schema(self.db_path)
        environment = {
            "TRIPPIE_VIDEO_PROVIDER": "mock-video",
            "TRIPPIE_AUDIO_PROVIDER": "mock-audio",
            "TRIPPIE_AUTONOMOUS_PRODUCTION": "1",
        }
        with patch.dict("os.environ", environment), patch(
            "studio.video_providers.get_video_provider", return_value=object()
        ), patch(
            "studio.autonomous_production.run_once",
            return_value={"status": "queued", "episode_id": 17},
        ) as autonomous:
            results = run_cycle(
                self.db_path, analytics_interval=86400, report_interval=86400
            )
        self.assertEqual(results["autonomous_production"]["status"], "queued")
        autonomous.assert_called_once()

    def test_process_lock_prevents_duplicate_supervisors_and_releases(self):
        lock_path = worker_lock_path(self.db_path)
        with WorkerProcessLock(lock_path):
            with self.assertRaises(WorkerAlreadyRunning):
                with WorkerProcessLock(lock_path):
                    self.fail("A second supervisor must not acquire the same lock.")
        with WorkerProcessLock(lock_path):
            pass

    def test_supervisor_recovers_after_cycle_exception_and_stops_gracefully(self):
        handlers = {}
        sleep_calls = {"count": 0}

        def register_signal(signum, handler):
            handlers[signum] = handler

        def fake_sleep(_seconds):
            sleep_calls["count"] += 1
            if sleep_calls["count"] == 6:
                handlers[signal.SIGTERM](None, None)

        with patch(
            "studio.worker_service.signal.signal",
            side_effect=register_signal,
        ), patch(
            "studio.worker_service.time.sleep",
            side_effect=fake_sleep,
        ), patch(
            "studio.worker_service.run_cycle",
            side_effect=[RuntimeError("temporary database issue"), {"status": "ok"}],
        ) as cycle:
            serve(self.db_path, poll_seconds=5)

        self.assertEqual(cycle.call_count, 2)
        with connect(self.db_path) as db:
            checkpoint = db.execute(
                "SELECT last_status, last_error FROM worker_checkpoints WHERE worker_name='supervisor_cycle'"
            ).fetchone()
        self.assertEqual(checkpoint["last_status"], "error")
        self.assertIn("temporary database issue", checkpoint["last_error"])

    def test_serve_refuses_to_start_when_another_process_owns_lock(self):
        with WorkerProcessLock(worker_lock_path(self.db_path)):
            with self.assertRaises(WorkerAlreadyRunning):
                serve(self.db_path, poll_seconds=5)

    def test_supervisor_schema_is_idempotent(self):
        init_supervisor_schema(self.db_path)
        init_supervisor_schema(self.db_path)
        with connect(self.db_path) as db:
            count = db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='worker_checkpoints'"
            ).fetchone()[0]
        self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
