import tempfile
import unittest
from pathlib import Path

from studio.production_worker import (
    _read_approved_script,
    build_generation_prompt,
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
        self.assertIn("# Pilot", prompt)

    def test_reviewed_script_is_parsed_into_ordered_structured_scenes(self):
        script = "\\n".join([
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
        script = "\\n".join(
            f"## Scene {number} — Location\\n**Time:** Day\\n"
            "**Visual:** Visible action.\\n**Action:** A person moves.\\n"
            "**Person** (Calm): Hello."
            for number in (1, 2, 4, 5)
        )
        with self.assertRaises(ValueError):
            parse_episode_scenes(script)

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

    def test_default_unconfigured_provider_does_not_change_queue(self):
        result = run_once("data/studio.db")
        self.assertEqual(result["status"], "blocked")
        self.assertIn("No video-generation provider is configured", result["message"])


if __name__ == "__main__":
    unittest.main()
