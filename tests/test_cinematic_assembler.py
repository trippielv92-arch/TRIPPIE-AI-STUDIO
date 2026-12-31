import tempfile
import unittest
from pathlib import Path

from studio.cinematic_assembler import (
    CinematicAssemblyError,
    PRESETS,
    validate_manifest,
    _safe_media_file,
    THEMES,
)


class CinematicManifestTests(unittest.TestCase):
    def test_valid_vertical_manifest_is_normalized(self):
        result = validate_manifest({
            "title": "Pilot",
            "aspect_ratio": "9:16",
            "scenes": [{"video": "incoming/scene1.mp4"}],
        })
        self.assertEqual(result["aspect_ratio"], "9:16")
        self.assertEqual(result["scenes"][0]["label"], "Scene 1")
        self.assertEqual(PRESETS["9:16"], (1080, 1920))

    def test_landscape_and_square_presets_exist(self):
        self.assertEqual(PRESETS["16:9"], (1920, 1080))
        self.assertEqual(PRESETS["1:1"], (1080, 1080))

    def test_empty_or_oversized_scene_list_is_rejected(self):
        for scenes in ([], [{"video": "x"}] * 101):
            with self.subTest(count=len(scenes)):
                with self.assertRaises(CinematicAssemblyError):
                    validate_manifest({"scenes": scenes})

    def test_invalid_aspect_ratio_fps_and_output_name_are_rejected(self):
        base = {"scenes": [{"video": "incoming/a.mp4"}]}
        for patch in (
            {"aspect_ratio": "4:3"},
            {"fps": 100},
            {"output_name": "../escape.mp4"},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(CinematicAssemblyError):
                    validate_manifest({**base, **patch})

    def test_supported_cinematic_themes_are_available(self):
        self.assertIn("cinematic_drama", THEMES)
        self.assertIn("bright_animation", THEMES)
        self.assertIn("fantasy", THEMES)
        for theme in THEMES:
            result = validate_manifest({
                "theme": theme,
                "scenes": [{"video": "incoming/scene.mp4"}],
            })
            self.assertEqual(result["theme"], theme)

    def test_unknown_theme_is_rejected(self):
        with self.assertRaises(CinematicAssemblyError):
            validate_manifest({
                "theme": "arbitrary-filter-injection",
                "scenes": [{"video": "incoming/scene.mp4"}],
            })

    def test_scene_requires_video_path(self):
        with self.assertRaises(CinematicAssemblyError):
            validate_manifest({"scenes": [{"label": "Missing clip"}]})

    def test_media_path_cannot_escape_media_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(CinematicAssemblyError):
                _safe_media_file(root, "../outside.mp4", extensions={".mp4"})

    def test_media_file_must_exist_inside_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "incoming").mkdir()
            with self.assertRaises(CinematicAssemblyError):
                _safe_media_file(root, "incoming/missing.mp4", extensions={".mp4"})


if __name__ == "__main__":
    unittest.main()
