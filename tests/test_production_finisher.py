"""Tests for cinematic dialogue captions, opening titles and episode end cards."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from studio.audio_assembler import AudioAssemblyError
from studio.audio_providers import AudioGenerationResult
from studio.production_finisher import finish_episode_video


class ProductionFinisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.media_root = self.root / "media"
        self.incoming = self.media_root / "incoming"
        self.incoming.mkdir(parents=True)
        self.video = self.incoming / "episode_audio.mp4"
        self.video.write_bytes(b"mixed-video")
        self.audio_files = []
        for index in range(4):
            path = self.incoming / f"dialogue_{index + 1}.wav"
            path.write_bytes(b"dialogue-audio")
            self.audio_files.append(path)
        self.audio_result = AudioGenerationResult(
            provider="test-audio",
            dialogue_files=tuple(self.audio_files),
            dialogue_timing=tuple(
                {
                    "scene_number": number,
                    "offset_seconds": 0.5,
                    "gain": 1.0,
                }
                for number in range(1, 5)
            ),
        )
        self.dialogue = [
            {"character": "Mara", "text": "Who sent this letter?"},
            {"character": "Tom", "text": "We need to leave now."},
            {"character": "Mara", "text": "I need the truth."},
            {"character": "Tom", "text": "That person should be dead."},
        ]
        self.timeline = [
            {"scene_number": number, "start_seconds": (number - 1) * 10.0, "duration_seconds": 10.0}
            for number in range(1, 5)
        ]
        self.font = self.root / "font.ttf"
        self.font.write_bytes(b"font-placeholder")

    def tearDown(self):
        self.temp.cleanup()

    def _fake_run(self, command, timeout=900):
        executable = Path(command[0]).name
        if executable == "ffprobe":
            if "json" in command:
                output = json.dumps({
                    "format": {"duration": "40.0"},
                    "streams": [
                        {"codec_type": "video", "codec_name": "h264"},
                        {"codec_type": "audio", "codec_name": "aac"},
                    ],
                })
            else:
                target = Path(command[-1])
                output = "2.0" if target.suffix == ".wav" else "40.0"
            return SimpleNamespace(stdout=output, stderr="", returncode=0)
        output_path = Path(command[-1])
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"finished-mp4")
        self.ffmpeg_command = command
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    def _finish(self, episode_number=1, planned_count=10):
        return finish_episode_video(
            video_path="incoming/episode_audio.mp4",
            audio_result=self.audio_result,
            dialogue_lines=self.dialogue,
            scene_timeline=self.timeline,
            episode_metadata={
                "episode_id": 7,
                "generation_count": 2,
                "series_title": "The First Signal",
                "episode_title": "The Familiar Photograph",
                "episode_number": episode_number,
                "planned_episode_count": planned_count,
            },
            media_root=self.media_root,
            output_path="incoming/assembled/episode_finished.mp4",
            project_root=self.root,
        )

    def test_burns_dialogue_and_creates_opening_endcard_and_srt(self):
        with patch(
            "studio.production_finisher.shutil.which",
            side_effect=lambda name: f"/usr/bin/{name}",
        ), patch(
            "studio.production_finisher._find_font",
            return_value=self.font,
        ), patch(
            "studio.production_finisher._run",
            side_effect=self._fake_run,
        ):
            result = self._finish()

        self.assertEqual(result["status"], "finished")
        self.assertEqual(result["subtitle_count"], 4)
        self.assertEqual(result["end_card"], "next_episode")
        final_video = self.media_root / result["media_path"]
        caption_file = self.root / result["caption_path"]
        self.assertTrue(final_video.is_file())
        self.assertTrue(caption_file.is_file())
        captions = caption_file.read_text(encoding="utf-8")
        self.assertIn("Mara: Who sent this letter?", captions)
        self.assertIn("Tom: That person should be dead.", captions)

        text_dir = self.root / "artifacts" / "captions" / "episode_7_generation_2" / "overlay_text"
        self.assertIn("The First Signal", (text_dir / "opening_title.txt").read_text(encoding="utf-8"))
        self.assertIn("NEXT EPISODE", (text_dir / "final_card.txt").read_text(encoding="utf-8"))
        filters = self.ffmpeg_command[self.ffmpeg_command.index("-vf") + 1]
        self.assertIn("drawbox", filters)
        self.assertIn("between(t,", filters)
        self.assertIn("drawtext", filters)

    def test_final_episode_gets_season_finale_card(self):
        with patch(
            "studio.production_finisher.shutil.which",
            side_effect=lambda name: f"/usr/bin/{name}",
        ), patch(
            "studio.production_finisher._find_font",
            return_value=self.font,
        ), patch(
            "studio.production_finisher._run",
            side_effect=self._fake_run,
        ):
            result = self._finish(episode_number=10, planned_count=10)
        self.assertEqual(result["end_card"], "season_finale")
        text_dir = self.root / "artifacts" / "captions" / "episode_7_generation_2" / "overlay_text"
        self.assertIn("SEASON FINALE", (text_dir / "final_card.txt").read_text(encoding="utf-8"))

    def test_invalid_dialogue_scene_reference_is_rejected(self):
        invalid_audio = AudioGenerationResult(
            provider="test-audio",
            dialogue_files=tuple(self.audio_files),
            dialogue_timing=tuple(
                {"scene_number": 99, "offset_seconds": 0.5, "gain": 1.0}
                for _ in range(4)
            ),
        )
        with patch(
            "studio.production_finisher.shutil.which",
            side_effect=lambda name: f"/usr/bin/{name}",
        ), patch(
            "studio.production_finisher._run",
            side_effect=self._fake_run,
        ), patch(
            "studio.production_finisher._find_font",
        ) as font:
            with self.assertRaises(AudioAssemblyError):
                finish_episode_video(
                    "incoming/episode_audio.mp4",
                    invalid_audio,
                    self.dialogue,
                    self.timeline,
                    {
                        "episode_id": 7, "generation_count": 2,
                        "series_title": "The First Signal",
                        "episode_title": "The Familiar Photograph",
                        "episode_number": 1, "planned_episode_count": 10,
                    },
                    self.media_root,
                    "incoming/assembled/invalid.mp4",
                    self.root,
                )
        font.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
