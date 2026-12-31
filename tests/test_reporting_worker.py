"""Tests for owner reports and notification delivery."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import create_app
from studio.db import connect, init_db
from studio.series_manager import create_story, register_episode
from studio.reporting_worker import (
    create_owner_report,
    list_notifications,
    list_owner_reports,
    mark_notification_read,
    process_notification_once,
    run_once,
)


class ReportingWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Communications Agent'"
            )
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def test_reports_pages_render_and_show_report_preview(self):
        app = create_app()
        app.config.update(TESTING=True, DATABASE=self.db_path)
        result = create_owner_report(self.db_path)
        client = app.test_client()
        listing = client.get("/reports")
        self.assertEqual(listing.status_code, 200)
        detail = client.get(f"/reports/{result['report_id']}")
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Owner Report", detail.data)

    def test_owner_report_shows_partial_platform_publication_links(self):
        story = create_story(self.db_path, "Partial Publish", "Drama", 1)
        episode = register_episode(
            self.db_path, story["id"], 1, "Episode One", 1, 10, "Summary."
        )
        with connect(self.db_path) as db:
            db.execute(
                "INSERT INTO episode_pipeline(episode_id, state) VALUES (?, 'distribution_pending')",
                (episode["id"],),
            )
            db.execute(
                """
                INSERT INTO distribution_jobs(
                    episode_id, platform, status, remote_id, result_json
                ) VALUES (?, 'youtube', 'published', 'yt-42', ?)
                """,
                (episode["id"], '{"post_id":"yt-42","url":"https://youtube.example/watch/yt-42"}'),
            )
            db.execute(
                """
                INSERT INTO distribution_jobs(
                    episode_id, platform, status, error
                ) VALUES (?, 'tiktok', 'blocked', 'Per-post consent required.')
                """,
                (episode["id"],),
            )
            db.commit()
        result = create_owner_report(self.db_path)
        content = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("https://youtube.example/watch/yt-42", content)
        self.assertIn("Per-post consent required.", content)
        self.assertIn("**blocked**", content)

    def test_report_agent_must_be_active(self):
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE agents SET status='paused' WHERE name='Communications Agent'"
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "Paused Report Agents"):
            run_once(self.db_path, 7)

    def test_report_is_saved_and_inbox_notification_enqueued(self):
        result = run_once(self.db_path, 7, report_type="daily")
        report_path = Path(result["report_path"])
        self.assertTrue(report_path.is_file())
        self.assertIn("Owner Report", report_path.read_text(encoding="utf-8"))
        reports = list_owner_reports(self.db_path)
        self.assertEqual(len(reports), 1)
        notifications = list_notifications(self.db_path, unread_only=True)
        inbox = [item for item in notifications if item["channel"] == "inbox"]
        self.assertEqual(len(inbox), 1)
        self.assertEqual(inbox[0]["status"], "pending")

    def test_inbox_notification_is_delivered_without_external_service(self):
        create_owner_report(self.db_path)
        result = process_notification_once(self.db_path)
        self.assertEqual(result["status"], "sent")
        notifications = list_notifications(self.db_path)
        inbox = next(
            item for item in notifications if item["channel"] == "inbox"
        )
        self.assertEqual(inbox["status"], "sent")
        self.assertIsNotNone(inbox["sent_at"])

    def test_notification_can_be_marked_read(self):
        create_owner_report(self.db_path)
        notification = list_notifications(self.db_path)[0]
        self.assertTrue(mark_notification_read(self.db_path, notification["id"]))
        self.assertFalse(mark_notification_read(self.db_path, notification["id"]))
        for remaining in list_notifications(self.db_path, unread_only=True):
            mark_notification_read(self.db_path, remaining["id"])
        self.assertEqual(list_notifications(self.db_path, unread_only=True), [])

    def test_unconfigured_email_is_blocked_without_repeated_attempts(self):
        from studio.reporting_worker import enqueue_notification
        enqueue_notification(
            self.db_path, "email", "Report ready", "Read the report.",
            recipient="owner@example.test",
        )
        # Remove unrelated desktop/inbox notifications so this test targets email.
        with connect(self.db_path) as db:
            db.execute("DELETE FROM notifications WHERE channel<>'email'")
            db.commit()
        with patch("studio.reporting_worker._send_email",
                   side_effect=RuntimeError("SMTP is not configured.")):
            result = process_notification_once(self.db_path)
        self.assertEqual(result["status"], "blocked")
        rows = list_notifications(self.db_path)
        email = next(item for item in rows if item["channel"] == "email")
        self.assertEqual(email["status"], "blocked")
        self.assertEqual(email["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
