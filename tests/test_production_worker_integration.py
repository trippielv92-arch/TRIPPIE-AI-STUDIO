"""Integration tests for the complete local production-worker hand-off.

All providers and FFmpeg boundaries are faked/mocked. These tests never call
external APIs or spend provider credits.
"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.audio_assembler import AudioAssemblyError
from studio.audio_providers import AudioGenerationResult
from studio.db import connect, init_db
from studio.production_pipeline import start_episode_generation
from studio.series_manager import (
    create_story,
    register_episode,
    save_episode_script,
    set_episode_status,
)
from studio.video_providers import VideoGenerationResult
from studio.production_worker import run_once


SCRIPT = """# The First Signal — Episode 1

## Scene 1 — Kitchen
**Time:** Morning
**Visual:** Mara stands beside a bright kitchen window.
**Action:** Mara opens a sealed letter.
**Mara** (Worried): Who sent this letter?

## Scene 2 — Garden
**Time:** Afternoon
**Visual:** Tom runs through the garden toward Mara.
**Action:** Tom points toward the old gate.
**Tom** (Urgent): We need to leave now.

## Scene 3 — Road
**Time:** Evening
**Visual:** Mara steps onto the quiet road.
**Action:** Mara looks toward the distant headlights.
**Mara** (Firm): I am not going without the truth.

## Scene 4 — Gate
**Time:** Night
**Visual:** The old gate slowly opens.
**Action:** A stranger appears in the darkness.
**Tom** (Whispering): That person should be dead.

## Cliffhanger
The stranger reveals a familiar family photograph.
"""


MASTER = """# The First Signal — Master Story

## Character Canon

### Mara
- **Role:** Protagonist
- **Appearance:** Short dark hair and a blue coat.
- **Personality:** Curious and determined.
- **Voice profile:** Warm mid-range voice, measured pace, Kenyan English.

### Tom
- **Role:** Friend
- **Appearance:** Tall with a green jacket.
- **Personality:** Loyal and energetic.
- **Voice profile:** Light tenor, quick rhythm, clear articulation.

## World Rules

- The town keeps its history hidden.
"""


class FakeVideoProvider:
    name = "test-video"

    def __init__(self):
        self.request = None

    def generate(self, request):
        self.request = request
        files = []
        for number in range(1, len(request.scenes) + 1):
            path = request.output_dir / f"scene_{number:03d}.mp4"
            path.write_bytes(b"fake-video-content")
            files.append(path)
        return VideoGenerationResult(
            provider=self.name,
            files=tuple(files),
            metadata={"output_mode": "scene_clips"},
        )


class FakeAudioProvider:
    name = "test-audio"

    def __init__(self, invalid_timing=False):
        self.request = None
        self.invalid_timing = invalid_timing

    def generate_audio(self, request):
        self.request = request
        files = []
        timing = []
        for index, line in enumerate(request.dialogue_lines, start=1):
            path = request.output_dir / f"dialogue_{index:03d}.wav"
            path.write_bytes(b"fake-audio-content")
            files.append(path)
            timing.append({
                "scene_number": 99 if self.invalid_timing else line["scene_number"],
                "offset_seconds": 0.25,
                "gain": 1.0,
            })
        return AudioGenerationResult(
            provider=self.name,
            dialogue_files=tuple(files),
            dialogue_timing=tuple(timing),
        )


class ProductionWorkerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        init_db(self.db_path)

        self.story = create_story(
            self.db_path,
            "The First Signal",
            "Human drama",
            1,
        )
        episode = register_episode(
            self.db_path,
            self.story["id"],
            1,
            "The Familiar Photograph",
            1,
            40,
            "Mara discovers a family secret.",
        )
        self.episode_id = episode["id"]

        script_path = self.root / "artifacts" / "scripts" / "episode_001.md"
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(SCRIPT, encoding="utf-8")
        save_episode_script(
            self.db_path,
            self.episode_id,
            "artifacts/scripts/episode_001.md",
            summary="Mara discovers a family secret.",
        )
        set_episode_status(
            self.db_path,
            self.episode_id,
            "script_ready",
            human_reviewed=True,
        )

        master_path = self.root / "artifacts" / "stories" / "master_story.md"
        master_path.parent.mkdir(parents=True, exist_ok=True)
        master_path.write_text(MASTER, encoding="utf-8")
        with connect(self.db_path) as db:
            db.execute(
                "UPDATE stories SET master_story_path=?, master_story_reviewed=1 WHERE id=?",
                ("artifacts/stories/master_story.md", self.story["id"]),
            )
            db.execute(
                "UPDATE agents SET status='active' WHERE name='Video Producer'"
            )
            db.commit()

        start_episode_generation(
            self.db_path,
            self.episode_id,
            "Create a cinematic visual episode from the approved script.",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _assembly_result(self):
        return {
            "status": "assembled",
            "media_path": "incoming/assembled/episode_visuals.mp4",
            "scene_timeline": [
                {"scene_number": 1, "start_seconds": 0.0, "duration_seconds": 5.0},
                {"scene_number": 2, "start_seconds": 5.0, "duration_seconds": 5.0},
                {"scene_number": 3, "start_seconds": 10.0, "duration_seconds": 5.0},
                {"scene_number": 4, "start_seconds": 15.0, "duration_seconds": 5.0},
            ],
        }

    def _run_with_mocks(self, video, audio, mixer):
        with patch(
            "studio.production_worker.assemble_episode",
            return_value=self._assembly_result(),
        ) as assemble, patch(
            "studio.production_worker.assemble_dialogue_audio",
            side_effect=mixer,
        ) as mix, patch(
            "studio.production_worker.finish_episode_video",
            return_value={
                "status": "finished",
                "media_path": "incoming/assembled/episode_final_finished.mp4",
                "caption_path": "artifacts/captions/episode_1.srt",
            },
        ) as finish, patch(
            "studio.production_pipeline.verify_incoming_video",
            return_value={
                "duration": 20.0,
                "width": 1080,
                "height": 1920,
                "video_codec": "h264",
                "audio_codec": "aac",
            },
        ):
            result = run_once(
                self.db_path,
                provider=video,
                audio_provider=audio,
            )
        return result, assemble, mix, finish

    def test_video_and_canon_bound_dialogue_are_mixed_before_qc_submission(self):
        video = FakeVideoProvider()
        audio = FakeAudioProvider()
        mixed_path = "incoming/assembled/episode_final_with_dialogue.mp4"

        def mix(*args, **kwargs):
            return {
                "status": "audio_mixed",
                "media_path": mixed_path,
                "dialogue_line_count": len(audio.request.dialogue_lines),
            }

        result, assemble, mixer, finish = self._run_with_mocks(video, audio, mix)

        self.assertEqual(result["status"], "submitted_for_qc")
        self.assertEqual(result["video_provider"], "test-video")
        self.assertEqual(result["audio_provider"], "test-audio")
        self.assertEqual(result["dialogue_line_count"], 4)
        self.assertEqual(result["media_path"], "incoming/assembled/episode_final_finished.mp4")
        self.assertEqual(result["audio_mix"]["media_path"], mixed_path)
        self.assertEqual(result["finishing"]["status"], "finished")
        self.assertEqual(len(video.request.scenes), 4)
        self.assertIn("Mara", video.request.metadata["character_profiles"])
        self.assertIn("direct in-scene character dialogue", video.request.prompt)
        self.assertEqual(audio.request.dialogue_lines[0]["character"], "Mara")
        self.assertEqual(audio.request.voice_profiles["Tom"]["voice_profile"], "Light tenor, quick rhythm, clear articulation.")
        assemble.assert_called_once()
        mixer.assert_called_once()
        finish.assert_called_once()

        with connect(self.db_path) as db:
            pipeline = db.execute(
                "SELECT state, media_path FROM episode_pipeline WHERE episode_id=?",
                (self.episode_id,),
            ).fetchone()
        self.assertEqual(pipeline["state"], "qc_pending")
        self.assertEqual(pipeline["media_path"], "incoming/assembled/episode_final_finished.mp4")

    def test_invalid_dialogue_timing_never_reaches_audio_mixer_or_qc(self):
        video = FakeVideoProvider()
        audio = FakeAudioProvider(invalid_timing=True)

        def mixer(*_args, **_kwargs):
            self.fail("The mixer must not receive invalid dialogue timing.")

        with patch(
            "studio.production_worker.assemble_episode",
            return_value=self._assembly_result(),
        ), patch(
            "studio.production_worker.assemble_dialogue_audio",
            side_effect=mixer,
        ), patch(
            "studio.production_pipeline.verify_incoming_video"
        ) as verify:
            with self.assertRaises(AudioAssemblyError):
                run_once(self.db_path, provider=video, audio_provider=audio)

        verify.assert_not_called()
        with connect(self.db_path) as db:
            pipeline = db.execute(
                "SELECT state, last_error FROM episode_pipeline WHERE episode_id=?",
                (self.episode_id,),
            ).fetchone()
        self.assertEqual(pipeline["state"], "generating")
        self.assertIn("unknown scene", pipeline["last_error"].lower())


if __name__ == "__main__":
    unittest.main(verbosity=2)
