import tempfile
import unittest
from pathlib import Path

from studio.audio_providers import (
    AudioGenerationRequest,
    AudioGenerationResult,
    AudioProviderError,
    AudioProviderNotConfigured,
    UnconfiguredAudioProvider,
    get_audio_provider,
    register_audio_provider,
    validate_audio_result,
)


class FakeAudioProvider:
    name = "test-audio"

    def generate_audio(self, request):
        return AudioGenerationResult(
            self.name,
            tuple(request.output_dir / f"line_{i}.wav" for i, _ in enumerate(request.dialogue_lines)),
            dialogue_timing=tuple(
                {"scene_number": line.get("scene_number", 1), "offset_seconds": i * 1.5}
                for i, line in enumerate(request.dialogue_lines)
            ),
        )


class AudioProviderTests(unittest.TestCase):
    def test_default_audio_provider_is_unconfigured(self):
        provider = get_audio_provider()
        self.assertIsInstance(provider, UnconfiguredAudioProvider)
        with self.assertRaises(AudioProviderNotConfigured):
            provider.generate_audio(
                AudioGenerationRequest(1, ({"character": "A", "line": "Hello"},), {}, Path("audio"))
            )

    def test_registered_provider_outputs_one_file_per_dialogue_line(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            lines = ({"character": "A", "line": "Hello"}, {"character": "B", "line": "Hi"})
            for index in range(len(lines)):
                (root / f"line_{index}.wav").write_bytes(b"audio-fixture")
            register_audio_provider(FakeAudioProvider())
            provider = get_audio_provider("test-audio")
            result = provider.generate_audio(AudioGenerationRequest(1, lines, {}, root))
            verified = validate_audio_result(result, root, len(lines))
            self.assertEqual(len(verified["dialogue_files"]), 2)
            self.assertIsNone(verified["background_music"])

    def test_audio_provider_must_return_exact_dialogue_line_count(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "one.wav").write_bytes(b"audio-fixture")
            result = AudioGenerationResult("fake", (root / "one.wav",), dialogue_timing=({"scene_number": 1, "offset_seconds": 0},))
            with self.assertRaises(AudioProviderError):
                validate_audio_result(result, root, 2)

    def test_audio_output_outside_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "inside"
            root.mkdir()
            outside = Path(temp) / "outside.wav"
            outside.write_bytes(b"audio-fixture")
            result = AudioGenerationResult("fake", (outside,), dialogue_timing=({"scene_number": 1, "offset_seconds": 0},))
            with self.assertRaises(AudioProviderError):
                validate_audio_result(result, root, 1)

    def test_dialogue_timing_is_required_and_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            line = root / "line.wav"
            line.write_bytes(b"speech")
            missing = AudioGenerationResult("fake", (line,))
            with self.assertRaises(AudioProviderError):
                validate_audio_result(missing, root, 1)
            invalid = AudioGenerationResult(
                "fake", (line,),
                dialogue_timing=({"scene_number": 1, "offset_seconds": -1},),
            )
            with self.assertRaises(AudioProviderError):
                validate_audio_result(invalid, root, 1)

    def test_optional_music_file_is_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            line = root / "line.wav"
            music = root / "music.mp3"
            line.write_bytes(b"speech")
            music.write_bytes(b"music")
            result = AudioGenerationResult("fake", (line,), background_music=music, dialogue_timing=({"scene_number": 1, "offset_seconds": 0},))
            verified = validate_audio_result(result, root, 1)
            self.assertEqual(verified["background_music"], music.resolve())


if __name__ == "__main__":
    unittest.main()
