import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import create_app
from studio.db import init_db, connect
from studio.series_manager import (
    create_story, set_story_documents, register_episode_plan,
    save_episode_script, set_episode_status, get_story, get_episode,
)


class CreativeDashboardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "studio.db")
        self.app = create_app()
        self.app.config.update(TESTING=True, DATABASE=self.db_path, SECRET_KEY="test")
        init_db(self.db_path)
        self.client = self.app.test_client()

        self.story = create_story(
            self.db_path, "The Hidden World", "Fantasy / superheroes", 1,
            target_audience="General audience",
        )
        story_dir = self.root / "artifacts" / "stories"
        story_dir.mkdir(parents=True)
        self.master_path = story_dir / "master.md"
        self.master_path.write_text("# Master Story\n\nThe complete canon.\n", encoding="utf-8")
        self.bible_path = story_dir / "bible.md"
        self.bible_path.write_text("# Series Bible\n\nThe premise and character world.\n", encoding="utf-8")
        set_story_documents(
            self.db_path, self.story["id"],
            master_story_path=str(self.master_path),
            series_bible_path=str(self.bible_path),
        )
        self.episodes = register_episode_plan(
            self.db_path,
            self.story["id"],
            [{
                "episode_number": 1,
                "title": "The Hidden Door",
                "source_start_line": 1,
                "source_end_line": 1,
                "summary": "A young inventor discovers a hidden entrance beneath her home.",
            }],
            source_line_count=1,
        )
        self.episode = self.episodes[0]
        self.script_path = self.root / "artifacts" / "scripts" / "episode-001.md"
        self.script_path.parent.mkdir(parents=True)
        self.script_path.write_text("# Episode 1\n\nA first draft.\n", encoding="utf-8")
        save_episode_script(
            self.db_path, self.episode["id"], str(self.script_path),
            summary="A first draft of the episode.",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_creative_library_and_story_workspace_render(self):
        response = self.client.get("/creative")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"The Hidden World", response.data)
        response = self.client.get(f"/creative/stories/{self.story['id']}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"The Hidden Door", response.data)
        self.assertIn(b"A first draft.", response.data)

    def test_master_story_edit_resets_human_review(self):
        with connect(self.db_path) as conn:
            conn.execute(
                "UPDATE stories SET master_story_reviewed=1 WHERE id=?",
                (self.story["id"],),
            )
            conn.commit()
        response = self.client.post(
            f"/creative/stories/{self.story['id']}/master/save",
            data={"master_story": "# Revised master story\n\nUpdated canon.\n"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(get_story(self.db_path, self.story["id"])["master_story_reviewed"], 0)
        self.assertIn("Updated canon", self.master_path.read_text(encoding="utf-8"))

    def test_master_story_review_requires_a_saved_document(self):
        response = self.client.post(
            f"/creative/stories/{self.story['id']}/master/review"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(get_story(self.db_path, self.story["id"])["master_story_reviewed"], 1)

    def test_episode_edit_resets_review_and_review_can_be_recorded(self):
        set_episode_status(self.db_path, self.episode["id"], "script_ready", human_reviewed=True)
        self.client.post(
            f"/creative/stories/{self.story['id']}/episodes/{self.episode['id']}/save",
            data={"script": "# Revised episode\n\nNew dialogue and action.\n"},
        )
        self.assertEqual(get_episode(self.db_path, self.episode["id"])["human_reviewed"], 0)
        self.assertIn("New dialogue", self.script_path.read_text(encoding="utf-8"))

        self.client.post(
            f"/creative/stories/{self.story['id']}/episodes/{self.episode['id']}/review"
        )
        self.assertEqual(get_episode(self.db_path, self.episode["id"])["human_reviewed"], 1)

    @patch("studio.routes.generate_episode_script")
    def test_episode_generation_is_locked_until_master_review(self, mock_generate):
        response = self.client.post(
            f"/creative/stories/{self.story['id']}/episodes/{self.episode['id']}/generate"
        )
        self.assertEqual(response.status_code, 302)
        mock_generate.assert_not_called()

    def test_production_queue_requires_reviewed_master_and_episode(self):
        response = self.client.post(
            f"/creative/stories/{self.story['id']}/episodes/{self.episode['id']}/produce"
        )
        self.assertEqual(response.status_code, 302)
        with connect(self.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM episode_pipeline").fetchone()[0]
        self.assertEqual(count, 0)

    def test_reviewed_episode_can_enter_generation_queue(self):
        with connect(self.db_path) as conn:
            conn.execute(
                "UPDATE stories SET master_story_reviewed=1 WHERE id=?",
                (self.story["id"],),
            )
            conn.commit()
        set_episode_status(
            self.db_path, self.episode["id"], "script_ready", human_reviewed=True
        )
        response = self.client.post(
            f"/creative/stories/{self.story['id']}/episodes/{self.episode['id']}/produce",
            data={"generation_prompt": "Preserve the approved character designs."},
        )
        self.assertEqual(response.status_code, 302)
        with connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT state, generation_prompt FROM episode_pipeline WHERE episode_id=?",
                (self.episode["id"],),
            ).fetchone()
        self.assertEqual(row["state"], "generating")
        self.assertIn("approved character designs", row["generation_prompt"])

    def test_script_review_rejects_episode_from_another_story(self):
        other = create_story(self.db_path, "Other Story", "Drama shorts", 1)
        response = self.client.post(
            f"/creative/stories/{other['id']}/episodes/{self.episode['id']}/review"
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(get_episode(self.db_path, self.episode["id"])["human_reviewed"], 0)

    def test_series_creation_rejects_invalid_episode_count(self):
        response = self.client.post(
            "/creative/stories",
            data={
                "title": "Invalid plan",
                "category": "Drama shorts",
                "premise": "A family faces a difficult decision.",
                "planned_episode_count": "0",
            },
        )
        self.assertEqual(response.status_code, 302)
        with connect(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM tasks WHERE task_type='series_planning'"
            ).fetchone()[0]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
