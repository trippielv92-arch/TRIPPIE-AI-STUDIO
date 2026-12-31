"""Tests for marketing metadata validation and QC gating."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import connect, init_db
from studio.marketing_worker import _parse_package, generate_marketing_package
from studio.thumbnail_renderer import ThumbnailRenderError
from studio.production_pipeline import (
    get_episode_pipeline,
    record_qc_result,
    start_episode_generation,
    submit_video_for_qc,
)
from studio.series_manager import (
    create_story,
    register_episode,
    save_episode_script,
    set_episode_status,
)


def valid_package():
    return {
        "campaign_angle": "A secret threatens a close-knit family.",
        "audience": "Teen and general drama viewers",
        "content_rating": "teen",
        "spoiler_policy": "Avoid revealing the final twist.",
        "hook": "One secret changes everything.",
        "thumbnail_brief": "The lead character faces a mysterious letter.",
        "alt_text": "A character holding a sealed letter.",
        "short_teaser": "A new secret is about to surface.",
        "platforms": {
            "youtube": {
                "title": "The Secret Letter | Episode 1",
                "description": "An original fictional drama.",
                "tags": ["drama", "fiction"],
                "hashtags": ["#Drama", "#OriginalStory"],
            },
            "tiktok": {
                "caption": "One letter changes everything.",
                "hashtags": ["#Drama", "#StoryTime"],
            },
            "instagram": {
                "caption": "A secret is closer than it seems.",
                "hashtags": ["#Drama", "#Series"],
            },
            "facebook": {
                "caption": "Watch the first chapter of this original drama.",
                "hashtags": ["#Drama"],
            },
        },
        "disclosure_notes": [],
        "posting_notes": ["Check platform-specific upload settings."],
    }


class MarketingWorkerTests(unittest.TestCase):
    def test_all_platform_metadata_is_required(self):
        package = valid_package()
        del package["platforms"]["tiktok"]
        with self.assertRaisesRegex(ValueError, "all four target platforms"):
            _parse_package(package)

    def test_platform_caption_limits_are_enforced(self):
        package = valid_package()
        package["platforms"]["instagram"]["caption"] = "x" * 2201
        with self.assertRaisesRegex(ValueError, "instagram caption"):
            _parse_package(package)

    def test_invalid_hashtags_are_rejected(self):
        package = valid_package()
        package["platforms"]["tiktok"]["hashtags"] = ["#good", "not-a-hashtag"]
        with self.assertRaisesRegex(ValueError, "invalid hashtag"):
            _parse_package(package)

    def test_valid_package_parses(self):
        parsed = _parse_package(json.dumps(valid_package()))
        self.assertEqual(set(parsed["platforms"]), {
            "youtube", "tiktok", "instagram", "facebook"
        })

    def test_package_generation_is_blocked_before_qc_approval(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = str(root / "data" / "studio.db")
            init_db(db_path)
            story = create_story(db_path, "Marketing Test", "Drama", 1)
            episode = register_episode(
                db_path, story["id"], 1, "Episode One", 1, 10, "A secret appears."
            )
            script_path = root / "artifacts" / "scripts" / "marketing_episode.md"
            script_path.parent.mkdir(parents=True, exist_ok=True)
            script_path.write_text("# Episode One\\nA secret appears.", encoding="utf-8")
            save_episode_script(
                db_path, episode["id"], str(script_path),
                summary="A secret appears.",
            )
            set_episode_status(db_path, episode["id"], "script_ready", human_reviewed=True)
            with connect(db_path) as db:
                db.execute(
                    "UPDATE stories SET master_story_reviewed=1 WHERE id=?",
                    (story["id"],),
                )
                db.commit()
            start_episode_generation(db_path, episode["id"], "Generate episode.")
            with self.assertRaisesRegex(ValueError, "QC-approved"):
                generate_marketing_package(
                    db_path, episode["id"],
                    generator=lambda **kwargs: valid_package(),
                )

    def test_package_is_saved_only_after_qc_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            db_path = str(root / "data" / "studio.db")
            init_db(db_path)
            story = create_story(db_path, "Marketing Test", "Drama", 1)
            episode = register_episode(
                db_path, story["id"], 1, "Episode One", 1, 10, "A secret appears."
            )
            script_path = root / "artifacts" / "scripts" / "marketing_episode.md"
            script_path.parent.mkdir(parents=True, exist_ok=True)
            script_path.write_text("# Episode One\\nA secret appears.", encoding="utf-8")
            save_episode_script(
                db_path, episode["id"], str(script_path),
                summary="A secret appears.",
            )
            set_episode_status(db_path, episode["id"], "script_ready", human_reviewed=True)
            with connect(db_path) as db:
                db.execute(
                    "UPDATE stories SET master_story_reviewed=1 WHERE id=?",
                    (story["id"],),
                )
                db.commit()
            start_episode_generation(db_path, episode["id"], "Generate episode.")
            with patch(
                "studio.production_pipeline.verify_incoming_video",
                return_value={
                    "verified": True, "path": "incoming/test.mp4",
                    "size_bytes": 1000, "duration_seconds": 30,
                    "width": 1080, "height": 1920, "video_codec": "h264",
                    "audio_present": True,
                    "verification_method": "test",
                },
            ):
                submit_video_for_qc(
                    db_path, episode["id"], "incoming/test.mp4", str(root / "media")
                )
            record_qc_result(db_path, episode["id"], {
                "decision": "pass",
                "summary": "All checks passed.",
                "checks": [{"criterion": "Visual and audio", "status": "pass", "evidence": "Samples passed."}],
                "issues": [],
            })
            with patch(
                "studio.marketing_worker.render_episode_thumbnails",
                side_effect=ThumbnailRenderError("drawtext unavailable"),
            ):
                with self.assertRaises(ThumbnailRenderError):
                    generate_marketing_package(
                        db_path, episode["id"],
                        generator=lambda **kwargs: valid_package(),
                    )
            self.assertEqual(
                get_episode_pipeline(db_path, episode["id"])["state"],
                "marketing_pending",
            )
            with patch(
                "studio.marketing_worker.render_episode_thumbnails",
                return_value={
                    "status": "generated",
                    "assets": {
                        "youtube": {
                            "path": "artifacts/marketing/episode_1/youtube_thumbnail.jpg",
                            "width": 1280, "height": 720, "format": "jpeg",
                        },
                    },
                },
            ) as render_thumbnails:
                result = generate_marketing_package(
                    db_path, episode["id"],
                    generator=lambda **kwargs: valid_package(),
                )
            self.assertEqual(result["pipeline"]["state"], "distribution_pending")
            self.assertTrue(result["package"]["qc_approved"])
            self.assertEqual(result["package"]["thumbnail_render_status"], "generated")
            self.assertIn("youtube", result["package"]["thumbnail_assets"])
            render_thumbnails.assert_called_once()


if __name__ == "__main__":
    unittest.main()
