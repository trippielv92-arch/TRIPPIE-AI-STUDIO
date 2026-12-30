import sqlite3
import tempfile
import unittest
from pathlib import Path

from studio.db import init_db, connect


class ProductionMigrationTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "legacy.db")

        # Simulate a database created before production evidence fields existed.
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE videos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    format TEXT NOT NULL DEFAULT 'vertical_short',
                    platform_targets TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'idea',
                    script TEXT NOT NULL DEFAULT '',
                    generator TEXT NOT NULL DEFAULT '',
                    qa_score INTEGER,
                    qa_notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("""
                INSERT INTO videos(title, category, status, script)
                VALUES (?, ?, ?, ?)
            """, (
                "Legacy test video",
                "Drama shorts",
                "queued",
                "Original story notes"
            ))

        init_db(self.db_path)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_legacy_video_is_preserved(self):
        with connect(self.db_path) as conn:
            video = conn.execute(
                "SELECT * FROM videos WHERE id=1"
            ).fetchone()

        self.assertEqual(video["title"], "Legacy test video")
        self.assertEqual(video["status"], "queued")
        self.assertEqual(video["script"], "Original story notes")

    def test_evidence_fields_are_added(self):
        expected = {
            "media_path",
            "media_verified_at",
            "technical_qa_status",
            "technical_qa_notes",
            "creative_review_status",
            "creative_reviewed_at",
            "creative_review_notes",
            "owner_approved_at",
            "publish_confirmed_at",
            "publish_reference",
        }

        with connect(self.db_path) as conn:
            actual = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA table_info(videos)"
                ).fetchall()
            }

        self.assertTrue(expected.issubset(actual))

    def test_safe_defaults_are_applied(self):
        with connect(self.db_path) as conn:
            video = conn.execute(
                "SELECT * FROM videos WHERE id=1"
            ).fetchone()

        self.assertEqual(video["technical_qa_status"], "not_checked")
        self.assertEqual(video["creative_review_status"], "not_reviewed")
        self.assertIsNone(video["owner_approved_at"])
        self.assertIsNone(video["publish_confirmed_at"])

    def test_repeated_initialization_preserves_evidence(self):
        with connect(self.db_path) as conn:
            conn.execute("""
                UPDATE videos
                SET technical_qa_status='passed',
                    technical_qa_notes='Test inspection'
                WHERE id=1
            """)
            conn.commit()

        init_db(self.db_path)

        with connect(self.db_path) as conn:
            video = conn.execute(
                "SELECT * FROM videos WHERE id=1"
            ).fetchone()

        self.assertEqual(video["technical_qa_status"], "passed")
        self.assertEqual(video["technical_qa_notes"], "Test inspection")


if __name__ == "__main__":
    unittest.main()
