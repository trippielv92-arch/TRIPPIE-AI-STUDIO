"""Tests for the autonomous episode production state machine."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import connect, init_db
from studio.production_pipeline import (
    build_episode_report,
    record_distribution_result,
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


class ProductionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)
        self.story = create_story(
            self.db_path,
            "Pipeline Test Series",
            "Drama",
            2,
        )
        self.episodes = []
        for number in (1, 2):
            episode = register_episode(
                self.db_path,
                self.story["id"],
                number,
                f"Episode {number}",
                number * 10,
                number * 10 + 9,
                f"Episode {number} summary",
            )
            save_episode_script(
                self.db_path,
                episode["id"],
                f"artifacts/scripts/episode_{number}.md",
                summary=f"Episode {number} script",
            )
            set_episode_status(
                self.db_path,
                episode["id"],
                "script_ready",
                human_reviewed=True,
            )
            self.episodes.append(episode["id"])
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE stories SET master_story_reviewed=1 WHERE id=?",
                (self.story["id"],),
            )
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def _start_first(self):
        return start_episode_generation(
            self.db_path,
            self.episodes[0],
            "Generate episode one using the approved script and canon.",
        )

    def _submit(self, episode_id):
        metadata = {
            "duration": 42.0,
            "width": 1080,
            "height": 1920,
            "video_codec": "h264",
        }
        with patch(
            "studio.production_pipeline.verify_incoming_video",
            return_value=metadata,
        ):
            return submit_video_for_qc(
                self.db_path,
                episode_id,
                "incoming/episode.mp4",
                str(self.root / "media"),
            )

    @staticmethod
    def _passing_report():
        return {
            "decision": "pass",
            "summary": "The episode meets all configured QC checks.",
            "checks": [
                {"criterion": "Media integrity", "status": "pass", "evidence": "Verified MP4."},
                {"criterion": "Script and continuity", "status": "pass", "evidence": "No mismatch found."},
            ],
            "issues": [],
        }

    @staticmethod
    def _failing_report():
        return {
            "decision": "revise",
            "summary": "A major character continuity issue remains.",
            "checks": [
                {"criterion": "Character continuity", "status": "fail", "evidence": "The lead character changes appearance."},
            ],
            "issues": [
                {
                    "severity": "major",
                    "description": "The lead character's appearance changes between scenes.",
                    "suggested_fix": "Regenerate affected scenes using the approved character reference.",
                }
            ],
        }

    def test_generation_requires_human_review_or_explicit_autonomous_approval(self):
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE episodes SET human_reviewed=0, autonomous_approved=0 WHERE id=?",
                (self.episodes[0],),
            )
            db.commit()
        with self.assertRaisesRegex(ValueError, "human-reviewed or explicitly approved"):
            start_episode_generation(
                self.db_path,
                self.episodes[0],
                "Generate episode one.",
            )

    def test_only_one_episode_can_generate_until_previous_passes_qc(self):
        self._start_first()
        with self.assertRaisesRegex(ValueError, "still generating or awaiting QC"):
            start_episode_generation(
                self.db_path,
                self.episodes[1],
                "Generate episode two.",
            )

        self._submit(self.episodes[0])
        result = record_qc_result(
            self.db_path,
            self.episodes[0],
            self._passing_report(),
        )
        self.assertEqual(result["next_action"], "marketing")

        # QC approval releases the Thinker even while Marketing is still pending.
        second = start_episode_generation(
            self.db_path,
            self.episodes[1],
            "Generate episode two.",
        )
        self.assertEqual(second["state"], "generating")

    def test_qc_rejection_returns_specific_correction_prompt_to_generator(self):
        self._start_first()
        self._submit(self.episodes[0])
        rejected = record_qc_result(
            self.db_path,
            self.episodes[0],
            self._failing_report(),
        )
        self.assertEqual(rejected["next_action"], "generator_correction")
        self.assertIn("Regenerate affected scenes", rejected["correction_prompt"])

        revised = start_episode_generation(
            self.db_path,
            self.episodes[0],
            "Regenerate the complete episode.",
        )
        self.assertEqual(revised["generation_count"], 2)
        self.assertIn("QC CORRECTION REQUEST", revised["generation_prompt"])
        self.assertIn("approved character reference", revised["generation_prompt"])

    def test_qc_approval_is_separate_from_marketing_and_distribution(self):
        self._start_first()
        with self.assertRaisesRegex(ValueError, "QC-approved"):
            save_marketing_package(
                self.db_path,
                self.episodes[0],
                {"title": "Episode One"},
            )

        self._submit(self.episodes[0])
        record_qc_result(
            self.db_path,
            self.episodes[0],
            self._passing_report(),
        )

        pipeline = save_marketing_package(
            self.db_path,
            self.episodes[0],
            {"title": "Episode One", "description": "A new episode."},
        )
        self.assertEqual(pipeline["state"], "distribution_pending")

        with self.assertRaisesRegex(ValueError, "confirmed post URL or platform post ID"):
            record_distribution_result(
                self.db_path,
                self.episodes[0],
                {"YouTube": {"status": "uploaded"}},
            )

        published = record_distribution_result(
            self.db_path,
            self.episodes[0],
            {"YouTube": {"post_id": "yt-123", "url": "https://youtube.example/watch/yt-123"}},
        )
        self.assertEqual(published["state"], "published")
        self.assertEqual(published["distribution_result"]["YouTube"]["post_id"], "yt-123")

    def test_three_failed_qc_revisions_escalate_without_fake_approval(self):
        self._start_first()
        for attempt in range(1, 4):
            self._submit(self.episodes[0])
            result = record_qc_result(
                self.db_path,
                self.episodes[0],
                self._failing_report(),
            )
            if attempt < 3:
                self.assertEqual(result["next_action"], "generator_correction")
                start_episode_generation(
                    self.db_path,
                    self.episodes[0],
                    "Correct the episode.",
                )
            else:
                self.assertEqual(result["next_action"], "owner_intervention")
                self.assertEqual(result["pipeline"]["state"], "blocked")

        report = build_episode_report(self.db_path, self.episodes[0])
        self.assertTrue(report["owner_action_required"])
        self.assertNotEqual(report["status"], "published")

    def test_qc_cannot_pass_when_any_check_fails(self):
        self._start_first()
        self._submit(self.episodes[0])
        report = self._passing_report()
        report["checks"].append({
            "criterion": "Audio sync",
            "status": "fail",
            "evidence": "Dialogue is out of sync.",
        })
        result = record_qc_result(self.db_path, self.episodes[0], report)
        self.assertEqual(result["next_action"], "generator_correction")
        self.assertEqual(result["pipeline"]["state"], "revision_requested")


if __name__ == "__main__":
    unittest.main()
