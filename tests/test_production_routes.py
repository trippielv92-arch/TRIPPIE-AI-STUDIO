import tempfile
import unittest
from pathlib import Path

from studio import create_app
from studio.db import init_db, connect


class ProductionRouteSecurityTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_studio.db")

        self.app = create_app()
        self.app.config.update(
            TESTING=True,
            DATABASE=self.db_path,
            SECRET_KEY="test-secret",
        )

        init_db(self.db_path)
        self.client = self.app.test_client()

        with connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO videos(title, category, status)
                VALUES (?, ?, ?)
                """,
                ("Test production video", "Drama shorts", "awaiting_qa"),
            )
            self.video_id = cursor.lastrowid
            conn.commit()

    def tearDown(self):
        self.temp_dir.cleanup()

    def get_video(self):
        with connect(self.db_path) as conn:
            return conn.execute(
                "SELECT * FROM videos WHERE id=?",
                (self.video_id,),
            ).fetchone()

    def test_direct_approval_is_blocked(self):
        self.client.post(
            f"/videos/{self.video_id}/status",
            data={"status": "approved"},
        )

        self.assertNotEqual(self.get_video()["status"], "approved")
        self.assertIsNone(self.get_video()["owner_approved_at"])

    def test_direct_publication_is_blocked(self):
        self.client.post(
            f"/videos/{self.video_id}/status",
            data={"status": "published"},
        )

        self.assertNotEqual(self.get_video()["status"], "published")
        self.assertIsNone(self.get_video()["publish_confirmed_at"])

    def test_passing_manual_qa_does_not_approve(self):
        self.client.post(
            f"/videos/{self.video_id}/qa",
            data={
                "qa_score": "90",
                "qa_notes": "Manual review test",
            },
        )

        video = self.get_video()

        self.assertEqual(video["status"], "awaiting_qa")
        self.assertEqual(video["qa_score"], 90)
        self.assertIsNone(video["owner_approved_at"])

    def test_failing_manual_qa_rejects_video(self):
        self.client.post(
            f"/videos/{self.video_id}/qa",
            data={
                "qa_score": "70",
                "qa_notes": "Failed review test",
            },
        )

        video = self.get_video()

        self.assertEqual(video["status"], "rejected")
        self.assertEqual(video["qa_score"], 70)

    def test_critical_failure_rejects_video(self):
        self.client.post(
            f"/videos/{self.video_id}/qa",
            data={
                "qa_score": "95",
                "qa_notes": "Critical failure",
                "critical_fail": "yes",
            },
        )

        self.assertEqual(self.get_video()["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
