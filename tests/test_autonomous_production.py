"""Tests for owner-controlled autonomous episode progression."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import connect, init_db
from studio.production_pipeline import (
    get_episode_pipeline,
    record_qc_result,
    submit_video_for_qc,
)
from studio.series_manager import (
    create_story,
    register_episode,
    save_episode_script,
    set_episode_status,
)
from studio.autonomous_production import run_once


class AutonomousProductionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)
        self.story = create_story(
            self.db_path,
            "Autonomous Test Series",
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
                f"Episode {number} summary with a meaningful story development.",
            )
            self.episodes.append(episode["id"])

        master_path = self.root / "artifacts" / "stories" / "master.md"
        master_path.parent.mkdir(parents=True, exist_ok=True)
        master_path.write_text("# Approved master story", encoding="utf-8")
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE stories SET master_story_path=?, master_story_reviewed=1 WHERE id=?",
                ("artifacts/stories/master.md", self.story["id"]),
            )
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Video Producer'"
            )
            db.commit()

    def tearDown(self):
        self.temp.cleanup()

    def _providers(self):
        return (
            patch("studio.autonomous_production.get_video_provider", return_value=object()),
            patch("studio.autonomous_production.get_audio_provider", return_value=object()),
        )

    def _enabled_environment(self):
        return {
            "TRIPPIE_AUTONOMOUS_PRODUCTION": "1",
            "TRIPPIE_VIDEO_PROVIDER": "test-video",
            "TRIPPIE_AUDIO_PROVIDER": "test-audio",
        }

    def _fake_script_writer(self, generated_numbers):
        def generate(db_path, story_id, episode_number, output_root, project_root):
            generated_numbers.append(episode_number)
            episode_id = self.episodes[episode_number - 1]
            target = Path(output_root) / f"episode_{episode_number:03d}.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                f"# Episode {episode_number}\n\n## Scene 1 — Placeholder\n",
                encoding="utf-8",
            )
            save_episode_script(
                db_path,
                episode_id,
                str(target),
                summary=f"Validated script for episode {episode_number}.",
            )
            return {"script_path": str(target), "episode_id": episode_id}
        return generate

    def test_autonomy_is_disabled_by_default(self):
        with patch("studio.autonomous_production.get_video_provider") as video:
            result = run_once(
                self.db_path,
                environ={"TRIPPIE_VIDEO_PROVIDER": "test-video"},
            )
        self.assertEqual(result["status"], "disabled")
        video.assert_not_called()

    def test_first_episode_is_generated_and_queued_only_after_explicit_opt_in(self):
        generated = []
        video_patch, audio_patch = self._providers()
        with video_patch, audio_patch, patch(
            "studio.autonomous_production.generate_episode_script",
            side_effect=self._fake_script_writer(generated),
        ) as script_writer:
            result = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="test-audio",
                environ=self._enabled_environment(),
            )

        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["episode_id"], self.episodes[0])
        self.assertTrue(result["script_generated"])
        self.assertEqual(generated, [1])
        script_writer.assert_called_once()
        pipeline = get_episode_pipeline(self.db_path, self.episodes[0])
        self.assertEqual(pipeline["state"], "generating")
        with connect(self.db_path) as db:
            episode = db.execute(
                "SELECT human_reviewed, autonomous_approved FROM episodes WHERE id=?",
                (self.episodes[0],),
            ).fetchone()
        self.assertEqual(episode["human_reviewed"], 0)
        self.assertEqual(episode["autonomous_approved"], 1)

    def test_next_episode_waits_until_previous_episode_passes_qc(self):
        generated = []
        video_patch, audio_patch = self._providers()
        with video_patch, audio_patch, patch(
            "studio.autonomous_production.generate_episode_script",
            side_effect=self._fake_script_writer(generated),
        ):
            first = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="test-audio",
                environ=self._enabled_environment(),
            )
            busy = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="test-audio",
                environ=self._enabled_environment(),
            )
            self.assertEqual(first["status"], "queued")
            self.assertEqual(busy["status"], "busy")
            self.assertEqual(generated, [1])

            with patch(
                "studio.production_pipeline.verify_incoming_video",
                return_value={
                    "duration": 30.0,
                    "width": 1080,
                    "height": 1920,
                    "video_codec": "h264",
                },
            ):
                submit_video_for_qc(
                    self.db_path,
                    self.episodes[0],
                    "incoming/episode_001.mp4",
                    str(self.root / "media"),
                )
            record_qc_result(
                self.db_path,
                self.episodes[0],
                {
                    "decision": "pass",
                    "summary": "The episode passed the required QC checks.",
                    "checks": [
                        {"criterion": "Media integrity", "status": "pass", "evidence": "Verified MP4."},
                        {"criterion": "Story continuity", "status": "pass", "evidence": "Canon respected."},
                    ],
                    "issues": [],
                },
            )

            second = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="test-audio",
                environ=self._enabled_environment(),
            )

        self.assertEqual(second["status"], "queued")
        self.assertEqual(second["episode_id"], self.episodes[1])
        self.assertEqual(generated, [1, 2])

    def test_owner_human_review_is_recorded_separately_and_clears_auto_approval(self):
        generated = []
        video_patch, audio_patch = self._providers()
        with video_patch, audio_patch, patch(
            "studio.autonomous_production.generate_episode_script",
            side_effect=self._fake_script_writer(generated),
        ):
            result = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="test-audio",
                environ=self._enabled_environment(),
            )
        self.assertEqual(result["status"], "queued")
        reviewed = set_episode_status(
            self.db_path,
            self.episodes[0],
            "script_ready",
            human_reviewed=True,
        )
        self.assertEqual(reviewed["human_reviewed"], 1)
        self.assertEqual(reviewed["autonomous_approved"], 0)

    def test_existing_unreviewed_script_is_never_auto_approved(self):
        manual_script = self.root / "artifacts" / "scripts" / "manual.md"
        manual_script.parent.mkdir(parents=True, exist_ok=True)
        manual_script.write_text("# Manually edited script", encoding="utf-8")
        save_episode_script(
            self.db_path,
            self.episodes[0],
            str(manual_script),
            summary="Manually prepared script.",
        )
        video_patch, audio_patch = self._providers()
        with video_patch, audio_patch, patch(
            "studio.autonomous_production.generate_episode_script"
        ) as generate:
            result = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="test-audio",
                environ=self._enabled_environment(),
            )

        self.assertEqual(result["status"], "waiting_for_review")
        self.assertEqual(result["episode_id"], self.episodes[0])
        generate.assert_not_called()
        self.assertIsNone(get_episode_pipeline(self.db_path, self.episodes[0]))

    def test_missing_audio_provider_blocks_autonomous_scripting(self):
        with patch("studio.autonomous_production.get_video_provider", return_value=object()), patch(
            "studio.autonomous_production.generate_episode_script"
        ) as generate:
            result = run_once(
                self.db_path,
                video_provider_name="test-video",
                audio_provider_name="",
                environ=self._enabled_environment(),
            )
        self.assertEqual(result["status"], "blocked")
        generate.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
