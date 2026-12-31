"""Tests for production readiness diagnostics."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import init_db
from studio.readiness import build_readiness_report, main


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "studio.db")
        init_db(self.db_path)

    def tearDown(self):
        self.temp.cleanup()

    def test_report_identifies_missing_providers_and_audio_execution(self):
        report = build_readiness_report(
            self.db_path,
            environ={"TRIPPIE_VIDEO_PROVIDER": "", "TRIPPIE_AUDIO_PROVIDER": ""},
        )
        names = {item["name"]: item for item in report["checks"]}
        self.assertEqual(report["status"], "not_ready")
        self.assertFalse(report["ready_for_generation"])
        self.assertEqual(names["Video generation provider"]["status"], "blocked")
        self.assertEqual(names["Dialogue and music provider"]["status"], "blocked")
        self.assertEqual(names["End-to-end dialogue execution"]["status"], "pass")
        self.assertEqual(names["Cinematic finishing"]["status"], "pass")
        self.assertFalse(report["social_accounts_checked"])

    def test_report_does_not_activate_paused_agents_or_modify_database(self):
        with sqlite3.connect(self.db_path) as db:
            db.execute("UPDATE agents SET status='paused' WHERE name='Video Producer'")
            db.commit()
        before = Path(self.db_path).read_bytes()
        build_readiness_report(
            self.db_path,
            environ={"TRIPPIE_VIDEO_PROVIDER": "", "TRIPPIE_AUDIO_PROVIDER": ""},
        )
        after = Path(self.db_path).read_bytes()
        self.assertEqual(before, after)
        with sqlite3.connect(self.db_path) as db:
            status = db.execute(
                "SELECT status FROM agents WHERE name='Video Producer'"
            ).fetchone()[0]
        self.assertEqual(status, "paused")

    def test_missing_database_is_reported_without_creating_it(self):
        missing = str(Path(self.temp.name) / "missing.db")
        report = build_readiness_report(
            missing,
            environ={"TRIPPIE_VIDEO_PROVIDER": "", "TRIPPIE_AUDIO_PROVIDER": ""},
        )
        self.assertEqual(report["checks"][0]["status"], "blocked")
        self.assertFalse(Path(missing).exists())

    @patch("studio.readiness.shutil.which", side_effect=lambda name: f"/usr/bin/{name}")
    def test_installed_media_tools_are_reported(self, _which):
        report = build_readiness_report(
            self.db_path,
            environ={"TRIPPIE_VIDEO_PROVIDER": "", "TRIPPIE_AUDIO_PROVIDER": ""},
        )
        names = {item["name"]: item for item in report["checks"]}
        self.assertEqual(names["FFmpeg"]["status"], "pass")
        self.assertEqual(names["FFprobe"]["status"], "pass")

    def test_cli_returns_nonzero_when_not_ready(self):
        with patch("sys.argv", ["readiness", "--database", self.db_path, "--json"]):
            self.assertEqual(main(), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
