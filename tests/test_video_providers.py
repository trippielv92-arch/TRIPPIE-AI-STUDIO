import tempfile
import unittest
from pathlib import Path

from studio.video_providers import (
    ProviderNotConfigured,
    UnconfiguredVideoProvider,
    VideoGenerationRequest,
    VideoGenerationResult,
    VideoProviderError,
    get_video_provider,
    register_video_provider,
    validate_generation_result,
)


class FakeProvider:
    name = "test-provider"

    def generate(self, request):
        return VideoGenerationResult(self.name, (request.output_dir / "clip.mp4",))


class VideoProviderTests(unittest.TestCase):
    def test_default_provider_is_explicitly_unconfigured(self):
        provider = get_video_provider()
        self.assertIsInstance(provider, UnconfiguredVideoProvider)
        with self.assertRaises(ProviderNotConfigured):
            provider.generate(VideoGenerationRequest(1, "prompt", Path("media/incoming")))

    def test_unknown_provider_is_not_silently_substituted(self):
        with self.assertRaises(ProviderNotConfigured):
            get_video_provider("missing-vendor")

    def test_register_provider_and_validate_real_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "clip.mp4"
            output.write_bytes(b"real-test-fixture")
            register_video_provider(FakeProvider())
            provider = get_video_provider("test-provider")
            result = provider.generate(VideoGenerationRequest(1, "prompt", root))
            self.assertEqual(validate_generation_result(result, root), (output.resolve(),))

    def test_provider_output_outside_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "inside"
            root.mkdir()
            outside = Path(temp) / "outside.mp4"
            outside.write_bytes(b"not allowed")
            result = VideoGenerationResult("fake", (outside,))
            with self.assertRaises(VideoProviderError):
                validate_generation_result(result, root)

    def test_provider_output_must_exist_and_be_nonempty(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = VideoGenerationResult("fake", (root / "missing.mp4",))
            with self.assertRaises(VideoProviderError):
                validate_generation_result(result, root)


if __name__ == "__main__":
    unittest.main()
