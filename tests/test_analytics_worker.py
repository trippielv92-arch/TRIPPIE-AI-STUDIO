"""Tests for platform analytics storage and reporting."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.analytics_worker import (
    analytics_summary,
    init_analytics_schema,
    run_once,
    save_metric_snapshot,
)
from studio.db import connect, init_db


class AnalyticsWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)
        with connect(self.db_path) as db:
            db.execute("UPDATE agents SET status='active' WHERE name='Analytics Agent'")
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def test_metric_snapshot_is_saved_and_summarized(self):
        save_metric_snapshot(
            self.db_path, "youtube", "video-1",
            {
                "views": 1000, "likes": 80, "comments": 12,
                "shares": 5, "watch_minutes": 450,
                "avg_watch_seconds": 27.0,
            },
            metric_date="2026-12-30",
            period_start="2026-12-01",
            period_end="2026-12-30",
            metric_scope="period",
        )
        summary = analytics_summary(
            self.db_path, "2026-12-01", "2026-12-31"
        )
        youtube = summary["by_platform"]["youtube"]
        self.assertEqual(summary["post_count"], 1)
        self.assertEqual(youtube["views"], 1000)
        self.assertEqual(youtube["likes"], 80)
        self.assertEqual(youtube["interaction_rate_by_views"], 0.097)
        self.assertEqual(youtube["scopes"], ["period"])

    def test_negative_metrics_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot be negative"):
            save_metric_snapshot(
                self.db_path, "tiktok", "video-1", {"views": -1}
            )

    def test_unsupported_platform_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unsupported analytics platform"):
            save_metric_snapshot(
                self.db_path, "unknown", "post-1", {"views": 10}
            )

    def test_analytics_agent_must_be_active(self):
        with connect(self.db_path) as db:
            db.execute("UPDATE agents SET status='paused' WHERE name='Analytics Agent'")
            db.commit()
        with self.assertRaisesRegex(ValueError, "Paused Analytics"):
            run_once(self.db_path, 6)

    def test_no_metrics_does_not_generate_ai_claims(self):
        with patch("studio.analytics_worker.collect_platform_metrics", return_value={}):
            result = run_once(
                self.db_path, 6,
                analyzer=lambda **kwargs: self.fail("Analyzer must not run without data."),
            )
        self.assertEqual(result["status"], "no_data")

    def test_report_is_saved_only_from_real_metric_rows(self):
        save_metric_snapshot(
            self.db_path, "tiktok", "tt-1",
            {"views": 500, "likes": 35, "comments": 4, "shares": 2},
            metric_date="2026-12-30",
        )
        with patch(
            "studio.analytics_worker.collect_platform_metrics",
            return_value={"tiktok": {"status": "collected", "saved": 1}},
        ):
            result = run_once(
                self.db_path, 6,
                analyzer=lambda **kwargs: "Measured data shows one TikTok post.",
                start_date="2026-12-01",
                end_date="2026-12-31",
            )
        self.assertEqual(result["status"], "completed")
        report = Path(result["report_path"])
        self.assertTrue(report.is_file())
        self.assertIn("Measured data shows", report.read_text(encoding="utf-8"))
        with connect(self.db_path) as db:
            count = db.execute("SELECT COUNT(*) FROM analytics_reports").fetchone()[0]
        self.assertEqual(count, 1)

    def test_facebook_complete_views_are_not_mislabeled_as_total_views(self):
        save_metric_snapshot(
            self.db_path, "facebook", "fb-1",
            {"complete_views": 40, "avg_watch_seconds": 3.5},
            metric_date="2026-12-30",
        )
        summary = analytics_summary(self.db_path)
        facebook = summary["by_platform"]["facebook"]
        self.assertEqual(facebook["complete_views"], 40)
        self.assertEqual(facebook["views"], 0)


if __name__ == "__main__":
    unittest.main()
