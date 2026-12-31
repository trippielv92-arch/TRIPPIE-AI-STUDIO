"""Tests for real thumbnail file generation and path boundaries."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from studio.thumbnail_renderer import (
    SIZES,
    ThumbnailRenderError,
    render_episode_thumbnails,
)


class ThumbnailRendererTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.media_root = self.root / "media"
        self.source = self.media_root / "incoming" / "episode.mp4"
        self.source.parent.mkdir(parents=True, exist_ok=True)
        self.source.write_bytes(b"qc-approved-video")
        self.output = self.root / "artifacts" / "marketing" / "episode_1"
        self.font = self.root / "font.ttf"
        self.font.write_bytes(b"font-placeholder")

    def tearDown(self):
        self.temp.cleanup()

    def _fake_run(self, command, timeout=120):
        if "ffprobe" in Path(command[0]).name:
            return SimpleNamespace(stdout="40.0", stderr="", returncode=0)
        output = Path(command[-1])
        output.write_bytes(b"jpeg-thumbnail")
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    def test_renders_four_real_platform_thumbnail_files(self):
        with patch(
            "studio.thumbnail_renderer.shutil.which",
            side_effect=lambda name: f"/usr/bin/{name}",
        ), patch(
            "studio.thumbnail_renderer._find_font",
            return_value=self.font,
        ), patch(
            "studio.thumbnail_renderer._run",
            side_effect=self._fake_run,
        ) as run:
            result = render_episode_thumbnails(
                self.media_root,
                "incoming/episode.mp4",
                {"hook": "One secret changes everything."},
                self.output,
                self.root,
            )

        self.assertEqual(result["status"], "generated")
        self.assertEqual(set(result["assets"]), set(SIZES))
        self.assertEqual(run.call_count, 5)
        for platform, (width, height) in SIZES.items():
            asset = result["assets"][platform]
            self.assertEqual((asset["width"], asset["height"]), (width, height))
            path = self.root / asset["path"]
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 0)
            self.assertFalse((self.output / f".{platform}_headline.txt").exists())

    def test_rejects_video_outside_media_root(self):
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"not allowed")
        with self.assertRaises(ThumbnailRenderError):
            render_episode_thumbnails(
                self.media_root,
                outside,
                {"hook": "A secret"},
                self.output,
                self.root,
            )

    def test_rejects_output_outside_marketing_artifact_directory(self):
        with self.assertRaises(ThumbnailRenderError):
            render_episode_thumbnails(
                self.media_root,
                "incoming/episode.mp4",
                {"hook": "A secret"},
                self.root / "artifacts" / "other",
                self.root,
            )

    def test_requires_ffmpeg_and_ffprobe(self):
        with patch(
            "studio.thumbnail_renderer.shutil.which",
            side_effect=lambda name: None if name == "ffmpeg" else "/usr/bin/ffprobe",
        ):
            with self.assertRaisesRegex(ThumbnailRenderError, "FFmpeg and FFprobe"):
                render_episode_thumbnails(
                    self.media_root,
                    "incoming/episode.mp4",
                    {"hook": "A secret"},
                    self.output,
                    self.root,
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
