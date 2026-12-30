import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from studio.media_verifier import (
    MediaVerificationError,
    verify_incoming_video,
)


class MediaVerifierTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "media"
        self.incoming = self.root / "incoming"
        self.incoming.mkdir(parents=True)

        self.video = self.incoming / "episode.mp4"
        self.video.write_bytes(b"fake test video bytes")

        self.probe_data = {
            "format": {"duration": "12.5"},
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 1280,
                    "height": 720,
                },
                {
                    "codec_type": "audio",
                    "codec_name": "aac",
                },
            ],
        }

    def tearDown(self):
        self.temp_dir.cleanup()

    def mocked_run(self, *args, **kwargs):
        command = args[0]

        if command[0] == "ffprobe":
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps(self.probe_data),
                stderr="",
            )

        if command[0] == "ffmpeg":
            return SimpleNamespace(
                returncode=0,
                stdout="",
                stderr="",
            )

        raise AssertionError("Unexpected command")

    @patch("studio.media_verifier.subprocess.run")
    def test_accepts_readable_mp4(self, mocked):
        mocked.side_effect = self.mocked_run

        result = verify_incoming_video(
            "incoming/episode.mp4",
            self.root,
        )

        self.assertTrue(result["verified"])
        self.assertEqual(result["duration_seconds"], 12.5)
        self.assertEqual(result["width"], 1280)
        self.assertEqual(result["height"], 720)
        self.assertTrue(result["audio_present"])
        self.assertEqual(mocked.call_count, 2)

    def test_rejects_path_traversal(self):
        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "../approved/episode.mp4",
                self.root,
            )

    def test_rejects_absolute_path(self):
        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                str(self.video.resolve()),
                self.root,
            )

    def test_rejects_non_mp4(self):
        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/episode.mov",
                self.root,
            )

    def test_rejects_missing_file(self):
        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/missing.mp4",
                self.root,
            )

    def test_rejects_empty_file(self):
        empty = self.incoming / "empty.mp4"
        empty.touch()

        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/empty.mp4",
                self.root,
            )

    def test_rejects_symbolic_link(self):
        link = self.incoming / "linked.mp4"
        link.symlink_to(self.video)

        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/linked.mp4",
                self.root,
            )

    @patch("studio.media_verifier.subprocess.run")
    def test_rejects_missing_video_stream(self, mocked):
        self.probe_data["streams"] = [
            {"codec_type": "audio", "codec_name": "aac"}
        ]
        mocked.side_effect = self.mocked_run

        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/episode.mp4",
                self.root,
            )

        self.assertEqual(mocked.call_count, 1)

    @patch("studio.media_verifier.subprocess.run")
    def test_rejects_failed_ffprobe(self, mocked):
        mocked.return_value = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="invalid file",
        )

        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/episode.mp4",
                self.root,
            )

    @patch("studio.media_verifier.subprocess.run")
    def test_rejects_failed_ffmpeg_decode(self, mocked):
        mocked.side_effect = [
            SimpleNamespace(
                returncode=0,
                stdout=json.dumps(self.probe_data),
                stderr="",
            ),
            SimpleNamespace(
                returncode=1,
                stdout="",
                stderr="decode error",
            ),
        ]

        with self.assertRaises(MediaVerificationError):
            verify_incoming_video(
                "incoming/episode.mp4",
                self.root,
            )


if __name__ == "__main__":
    unittest.main()
