import tempfile
import unittest
from pathlib import Path

from studio.production_worker import (
    _read_approved_script,
    build_generation_prompt,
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
