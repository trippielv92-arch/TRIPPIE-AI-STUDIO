"""Tests for the social distribution queue and its safety gates."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import connect, init_db
from studio.production_pipeline import (
    record_qc_result,
    save_marketing_package,
    start_episode_generation,
    submit_video_for_qc,
)
from studio.series_manager import (
    create_story,
    register_episode,
    save_episode_script,
    set_episode_status,
)
from studio.social_publishing_worker import (
    init_distribution_schema,
    list_distribution_jobs,
    queue_approved_episode,
    run_once,
    set_distribution_consent,
    set_public_media_url,
)


PACKAGE = {
    "platforms": {
        "youtube": {"title": "Test episode", "description": "A test.", "tags": [], "hashtags": []},
        "tiktok": {"caption": "A test.", "hashtags": []},
        "instagram": {"caption": "A test.", "hashtags": []},
        "facebook": {"caption": "A test.", "hashtags": []},
    }
}


class SocialDistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)
        self.story = create_story(self.db_path, "Distribution Test", "Drama", 1)
        self.episode = register_episode(
            self.db_path, self.story["id"], 1, "Episode One", 1, 10, "A test story."
        )
        script_path = self.root / "artifacts" / "scripts" / "episode.md"
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text("# Episode One\\nA test story.", encoding="utf-8")
        save_episode_script(
            self.db_path, self.episode["id"], str(script_path), summary="A test story."
        )
        set_episode_status(
            self.db_path, self.episode["id"], "script_ready", human_reviewed=True
        )
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE stories SET master_story_reviewed=1 WHERE id=?",
                (self.story["id"],),
            )
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Distribution Manager'"
            )
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def _advance_to_marketing(self):
        start_episode_generation(self.db_path, self.episode["id"], "Generate.")
        with patch(
            "studio.production_pipeline.verify_incoming_video",
            return_value={
                "verified": True, "path": "incoming/episode.mp4",
                "size_bytes": 1000, "duration_seconds": 30,
                "width": 1080, "height": 1920, "video_codec": "h264",
                "audio_present": True, "verification_method": "test",
            },
        ):
            submit_video_for_qc(
                self.db_path, self.episode["id"], "incoming/episode.mp4",
                str(self.root / "media"),
            )
        record_qc_result(self.db_path, self.episode["id"], {
            "decision": "pass",
            "summary": "All required checks passed.",
            "checks": [{"criterion": "Quality", "status": "pass", "evidence": "Passed."}],
            "issues": [],
        })
        save_marketing_package(self.db_path, self.episode["id"], PACKAGE)

    def test_distribution_queue_requires_qc_approved_marketing_package(self):
        init_distribution_schema(self.db_path)
        with self.assertRaisesRegex(ValueError, "QC-approved"):
            queue_approved_episode(self.db_path, self.episode["id"])

    def test_queue_creates_one_job_per_platform_after_qc(self):
        self._advance_to_marketing()
        jobs = queue_approved_episode(self.db_path, self.episode["id"])
        self.assertEqual({job["platform"] for job in jobs}, {
            "youtube", "tiktok", "instagram", "facebook"
        })
        self.assertTrue(all(job["status"] == "queued" for job in jobs))

    def test_paused_distribution_agent_cannot_publish(self):
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE agents SET status='paused' WHERE name='Distribution Manager'"
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "Paused Distribution"):
            run_once(self.db_path, 5)

    def test_tiktok_consent_requires_supported_privacy_level(self):
        self._advance_to_marketing()
        queue_approved_episode(self.db_path, self.episode["id"])
        with self.assertRaisesRegex(ValueError, "Unsupported TikTok privacy"):
            set_distribution_consent(
                self.db_path, self.episode["id"], "tiktok", "PUBLIC"
            )
        self.assertTrue(set_distribution_consent(
            self.db_path, self.episode["id"], "tiktok", "SELF_ONLY"
        ))

    def test_meta_media_url_must_be_public_https(self):
        self._advance_to_marketing()
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            set_public_media_url(
                self.db_path, self.episode["id"], "http://localhost/video.mp4"
            )
        self.assertTrue(set_public_media_url(
            self.db_path, self.episode["id"], "https://media.example.com/episode.mp4"
        ))

    def test_blocked_jobs_are_not_retried_endlessly(self):
        self._advance_to_marketing()
        queue_approved_episode(self.db_path, self.episode["id"])
        jobs = list_distribution_jobs(self.db_path, self.episode["id"])
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE distribution_jobs SET status='blocked', error='No token' "
                "WHERE episode_id=?",
                (self.episode["id"],),
            )
            db.commit()
        result = run_once(self.db_path, 5)
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(all(
            item["status"] == "blocked"
            for item in list_distribution_jobs(self.db_path, self.episode["id"])
        ))


if __name__ == "__main__":
    unittest.main()
