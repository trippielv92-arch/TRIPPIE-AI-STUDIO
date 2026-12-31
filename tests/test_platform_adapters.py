"""Tests for social platform adapter consent and configuration guards."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.platform_adapters import (
    ConsentRequired,
    PlatformNotConfigured,
    PublicMediaRequired,
    publish_instagram_reel,
    publish_tiktok_video,
    publish_youtube_video,
)
from studio.social_credentials import connection_status


class PlatformAdapterSafetyTests(unittest.TestCase):
    def test_tiktok_requires_explicit_per_post_consent(self):
        with patch("studio.platform_adapters._require", return_value="fake-token"):
            with self.assertRaises(ConsentRequired):
                publish_tiktok_video(
                    "not-used.mp4",
                    {"platforms": {"tiktok": {"caption": "Caption"}}},
                    consent=None,
                )

    def test_tiktok_privacy_must_be_available_for_authorized_creator(self):
        with patch("studio.platform_adapters._require", return_value="fake-token"), \
             patch("studio.platform_adapters._tiktok_creator_info",
                   return_value={"privacy_level_options": ["SELF_ONLY"]}):
            with tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "test.mp4"
                path.write_bytes(b"test")
                with self.assertRaisesRegex(ConsentRequired, "not available"):
                    publish_tiktok_video(
                        path,
                        {"platforms": {"tiktok": {"caption": "Caption"}}},
                        {"confirmed": True, "privacy_level": "PUBLIC_TO_EVERYONE"},
                    )

    def test_instagram_requires_public_https_media_url(self):
        with patch("studio.platform_adapters._require", return_value="fake"):
            with self.assertRaises(PublicMediaRequired):
                publish_instagram_reel(
                    {"platforms": {"instagram": {"caption": "Caption"}}},
                    "",
                )

    def test_youtube_requires_explicit_privacy_policy(self):
        with patch("studio.platform_adapters._youtube_access_token", return_value="fake"), \
             patch("studio.platform_adapters.get_secret", return_value=None):
            with self.assertRaises(PlatformNotConfigured):
                publish_youtube_video(
                    "not-used.mp4",
                    {"platforms": {"youtube": {"title": "Title", "description": ""}}},
                )

    def test_connection_status_never_returns_secret_values(self):
        with patch("studio.social_credentials.get_secret", return_value="sensitive-token"):
            status = connection_status()
        self.assertTrue(status["youtube"]["configured"])
        self.assertNotIn("sensitive-token", repr(status))
        self.assertTrue(all(
            isinstance(value, bool)
            for platform in status.values()
            for value in platform["credentials"].values()
        ))


if __name__ == "__main__":
    unittest.main()
