import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from studio.production_worker import (
    _read_approved_script,
    _validate_scene_timeline,
    build_audio_generation_request,
    build_generation_prompt,
    parse_character_voice_profiles,
    parse_episode_scenes,
    run_once,
)


class ProductionWorkerTests(unittest.TestCase):
    def test_prompt_includes_approved_script_and_production_constraints(self):
        prompt = build_generation_prompt(
            "Create a cinematic episode.",
            "# Pilot\nA story with characters.",
            {"episode_title": "Pilot"},
        )
        self.assertIn("APPROVED EPISODE SCRIPT", prompt)
        self.assertIn("direct in-scene character dialogue", prompt)
        self.assertIn("synthesize the approved lines separately", prompt)
        self.assertIn("# Pilot", prompt)

    def test_reviewed_script_is_parsed_into_ordered_structured_scenes(self):
        script = "\n".join([
            "## Scene 1 — Kitchen",
            "**Time:** Morning",
            "**Visual:** A bright kitchen with a window.",
            "**Action:** Mara opens a letter.",
            "**Mara** (Worried): What does it say?",
            "**Sound:** Paper rustles",
            "**Transition:** Cut",
            "",
            "## Scene 2 — Garden",
            "**Time:** Afternoon",
            "**Visual:** A garden in sunlight.",
            "**Action:** Tom runs toward Mara.",
            "**Tom** (Urgent): We need to leave.",
            "**Sound:** Birds",
            "**Transition:** Cut",
            "",
            "## Scene 3 — Road",
            "**Time:** Evening",
            "**Visual:** A car approaches the gate.",
            "**Action:** Mara steps into the road.",
            "**Mara** (Firm): Stop right there.",
            "**Sound:** Engine",
            "**Transition:** Cut",
            "",
            "## Scene 4 — Gate",
            "**Time:** Night",
            "**Visual:** The gate swings open.",
            "**Action:** A shadow appears.",
            "**Tom** (Whispering): Who is that?",
            "**Sound:** Gate creaks",
            "**Transition:** Fade",
            "",
            "## Cliffhanger",
            "A stranger steps forward.",
        ])
        scenes = parse_episode_scenes(script)
        self.assertEqual(len(scenes), 4)
        self.assertEqual(scenes[0]["location"], "Kitchen")
        self.assertEqual(scenes[0]["dialogue"][0]["character"], "Mara")
        self.assertEqual(scenes[3]["transition"], "Fade")

    def test_scene_parser_rejects_missing_or_out_of_order_scenes(self):
        with self.assertRaises(ValueError):
            parse_episode_scenes("## Scene 1 — Only scene")
        script = "\n".join(
            f"## Scene {number} — Location\n**Time:** Day\n"
            "**Visual:** Visible action.\n**Action:** A person moves.\n"
            "**Person** (Calm): Hello."
            for number in (1, 2, 4, 5)
        )
        with self.assertRaises(ValueError):
            parse_episode_scenes(script)

    def test_character_voice_profiles_are_extracted_from_master_canon(self):
        master = """# Story — Master Story

## Character Canon

### Mara
- **Role:** Protagonist
- **Appearance:** Short dark hair and a blue coat.
- **Personality:** Curious and determined.
- **Motivation:** Find her missing brother.
- **Voice profile:** Warm mid-range voice, measured pace, Kenyan English.

### Tom
- **Role:** Friend
- **Appearance:** Tall with a green jacket.
- **Personality:** Loyal and energetic.
- **Motivation:** Protect Mara.
- **Voice profile:** Light tenor, quick rhythm, clear articulation.

## World Rules

- The town is isolated.
"""
        profiles = parse_character_voice_profiles(master)
        self.assertIn("Mara", profiles)
        self.assertIn("Warm mid-range voice", profiles["Mara"]["voice_profile"])
        self.assertIn("blue coat", profiles["Mara"]["appearance"])

    def test_audio_request_preserves_dialogue_order_and_character_voices(self):
        master = """## Character Canon

### Mara
- **Role:** Protagonist
- **Appearance:** Short dark hair.
- **Personality:** Brave.
- **Voice profile:** Warm mid-range voice.

### Tom
- **Role:** Friend
- **Appearance:** Green jacket.
- **Personality:** Loyal.
- **Voice profile:** Light tenor.
"""
        scenes = (
            {
                "scene_number": 1,
                "location": "Kitchen",
                "dialogue": [
                    {"character": "Mara", "line": "Are you ready?", "delivery": "Calm"},
                    {"character": "Tom", "line": "Let's go.", "delivery": "Urgent"},
                ],
            },
        )
        request = build_audio_generation_request(7, scenes, master, Path("audio/episode_7"))
        self.assertEqual(len(request.dialogue_lines), 2)
        self.assertEqual(request.dialogue_lines[0]["character"], "Mara")
        self.assertEqual(request.dialogue_lines[1]["text"], "Let's go.")
        self.assertEqual(request.voice_profiles["Tom"]["voice_profile"], "Light tenor.")

    def test_audio_request_rejects_speakers_missing_from_canon(self):
        with self.assertRaises(ValueError):
            build_audio_generation_request(
                1,
                ({"scene_number": 1, "location": "Road",
                  "dialogue": [{"character": "Unknown", "line": "Hello"}]},),
                "## Character Canon\n\n### Mara\n- **Appearance:** Coat\n- **Voice profile:** Warm",
                Path("audio"),
            )

    def test_empty_script_or_prompt_is_rejected(self):
        with self.assertRaises(ValueError):
            build_generation_prompt("prompt", " ", {})
        with self.assertRaises(ValueError):
            build_generation_prompt("", "script", {})

    def test_script_must_be_inside_artifacts_scripts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            allowed = root / "artifacts" / "scripts"
            allowed.mkdir(parents=True)
            script = allowed / "episode.md"
            script.write_text("Approved script", encoding="utf-8")
            self.assertEqual(
                _read_approved_script(root, "artifacts/scripts/episode.md"),
                "Approved script",
            )
            outside = root / "outside.md"
            outside.write_text("not approved", encoding="utf-8")
            with self.assertRaises(ValueError):
                _read_approved_script(root, str(outside))

    def test_complete_episode_timeline_must_cover_every_scene_in_order(self):
        timeline = [
            {"scene_number": 1, "start_seconds": 0.0, "duration_seconds": 5.0},
            {"scene_number": 2, "start_seconds": 5.0, "duration_seconds": 4.0},
        ]
        self.assertEqual(_validate_scene_timeline(timeline, 2), timeline)
        with self.assertRaises(ValueError):
            _validate_scene_timeline([timeline[0], {
                "scene_number": 3, "start_seconds": 5.0, "duration_seconds": 4.0,
            }], 2)
        with self.assertRaises(ValueError):
            _validate_scene_timeline(timeline[:1], 2)

    def test_complete_episode_timeline_rejects_invalid_durations(self):
        with self.assertRaises(ValueError):
            _validate_scene_timeline(
                [{"scene_number": 1, "start_seconds": 0.0, "duration_seconds": 0.0}],
                1,
            )

    def test_audio_provider_is_required_before_video_generation_is_called(self):
        video_provider = Mock()
        video_provider.name = "fake-video"

        with patch.dict("os.environ", {"TRIPPIE_AUDIO_PROVIDER": ""}):
            result = run_once("unused.db", provider=video_provider)

        self.assertEqual(result["status"], "blocked")
        self.assertIn("No dialogue audio provider is configured", result["message"])
        video_provider.generate.assert_not_called()

    def test_default_unconfigured_provider_does_not_change_queue(self):
        result = run_once("data/studio.db")
        self.assertEqual(result["status"], "blocked")
        self.assertIn("No video-generation provider is configured", result["message"])


if __name__ == "__main__":
    unittest.main()
