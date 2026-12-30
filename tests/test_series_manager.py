import tempfile
import unittest
from pathlib import Path

from studio.db import init_db, connect
from studio.series_manager import (
    create_story,
    get_story,
    register_episode,
    get_episode,
    list_episodes,
    save_episode_script,
    set_episode_status,
    save_continuity,
    get_continuity,
    enqueue_episode,
    list_production_queue,
    list_episode_events,
)


class SeriesManagerTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "studio.db")
        init_db(self.db_path)

        self.story = create_story(
            self.db_path,
            title="The King's Daughter",
            category="Drama",
            planned_episode_count=60,
            target_audience="General audience",
        )
        self.story_id = self.story["id"]

    def tearDown(self):
        self.temp.cleanup()

    def add_episode(self, number, start, end):
        return register_episode(
            self.db_path,
            self.story_id,
            number,
            f"Episode {number}",
            start,
            end,
        )

    def prepare_for_production(self, episode):
        path = Path(self.temp.name) / f"{episode['episode_code']}.md"
        path.write_text("# Test episode\n\nA complete test script.")

        save_episode_script(
            self.db_path,
            episode["id"],
            str(path),
            summary="Test episode summary",
        )

        set_episode_status(
            self.db_path,
            episode["id"],
            "qa_pending",
        )

        return set_episode_status(
            self.db_path,
            episode["id"],
            "qa_passed",
            human_reviewed=True,
        )

    def test_story_gets_permanent_id(self):
        self.assertEqual(self.story["story_code"], "STORY-0001")
        self.assertEqual(get_story(self.db_path, self.story_id)["title"],
                         "The King's Daughter")

    def test_episode_ids_and_order(self):
        second = self.add_episode(2, 51, 100)
        first = self.add_episode(1, 1, 50)

        self.assertEqual(first["episode_code"], "STORY-0001-E001")
        self.assertEqual(second["episode_code"], "STORY-0001-E002")

        episodes = list_episodes(self.db_path, self.story_id)
        self.assertEqual(
            [item["episode_number"] for item in episodes],
            [1, 2],
        )

    def test_rejects_invalid_source_lines(self):
        with self.assertRaises(ValueError):
            self.add_episode(1, 50, 10)

    def test_rejects_episode_beyond_series_length(self):
        with self.assertRaises(ValueError):
            self.add_episode(61, 1, 10)

    def test_episode_script_is_saved(self):
        episode = self.add_episode(1, 1, 50)
        updated = save_episode_script(
            self.db_path,
            episode["id"],
            "/test/episode-1.md",
            artifact_id=123,
        )

        self.assertEqual(updated["status"], "script_ready")
        self.assertEqual(updated["script_artifact_id"], 123)

    def test_continuity_is_saved_and_retrieved(self):
        data = {
            "characters": {"Elena": "Has discovered the secret"},
            "unresolved_threads": ["Who wrote the letter?"],
        }

        save_continuity(self.db_path, self.story_id, 1, data)
        result = get_continuity(self.db_path, self.story_id, 1)

        self.assertEqual(result[0]["continuity"], data)

    def test_episode_requires_human_review_for_qa_pass(self):
        episode = self.add_episode(1, 1, 50)

        path = Path(self.temp.name) / "episode-review-test.md"
        path.write_text("# Episode\n\nTest script.")

        save_episode_script(
            self.db_path,
            episode["id"],
            str(path),
        )

        set_episode_status(
            self.db_path,
            episode["id"],
            "qa_pending",
        )

        with self.assertRaises(ValueError):
            set_episode_status(
                self.db_path,
                episode["id"],
                "qa_passed",
                human_reviewed=False,
            )

        unchanged = get_episode(self.db_path, episode["id"])
        self.assertEqual(unchanged["status"], "qa_pending")

    def test_cannot_queue_episode_before_qa(self):
        episode = self.add_episode(1, 1, 50)

        with self.assertRaises(ValueError):
            enqueue_episode(self.db_path, episode["id"])

    def test_cannot_skip_an_unproduced_episode(self):
        first = self.add_episode(1, 1, 50)
        second = self.add_episode(2, 51, 100)

        self.prepare_for_production(first)
        self.prepare_for_production(second)

        with self.assertRaises(ValueError):
            enqueue_episode(self.db_path, second["id"])

    def test_cannot_queue_incomplete_series(self):
        episode = self.add_episode(1, 1, 50)
        self.prepare_for_production(episode)

        with self.assertRaises(ValueError):
            enqueue_episode(self.db_path, episode["id"])

    def test_episode_one_can_be_queued_after_review(self):
        # Use a complete one-episode series for this production test.
        story = create_story(
            self.db_path,
            title="One Episode Test",
            category="Drama",
            planned_episode_count=1,
        )

        episode = register_episode(
            self.db_path,
            story["id"],
            1,
            "Episode 1",
            1,
            50,
        )
        self.prepare_for_production(episode)

        result = enqueue_episode(
            self.db_path,
            episode["id"],
            provider="Not configured",
        )

        self.assertEqual(result["status"], "production_queued")

        queue = list_production_queue(self.db_path, story["id"])
        self.assertEqual(len(queue), 1)
        self.assertEqual(queue[0]["episode_code"], "STORY-0002-E001")

    def test_events_are_recorded(self):
        episode = self.add_episode(1, 1, 50)
        events = list_episode_events(self.db_path, self.story_id)

        self.assertTrue(
            any(
                event["episode_id"] == episode["id"]
                and event["event"] == "episode_registered"
                for event in events
            )
        )

    def test_existing_agent_records_are_preserved(self):
        with connect(self.db_path) as db:
            agents = db.execute(
                "SELECT COUNT(*) FROM agents"
            ).fetchone()[0]

        self.assertEqual(agents, 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class SeriesPlanningTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp.name) / "studio.db")
        init_db(self.db_path)

        self.story = create_story(
            self.db_path,
            title="The King's Daughter",
            category="Drama",
            planned_episode_count=3,
            target_audience="General audience",
        )
        self.story_id = self.story["id"]

    def tearDown(self):
        self.temp.cleanup()

    def valid_plan(self):
        return [
            {
                "episode_number": 1,
                "title": "The Discovery",
                "source_start_line": 1,
                "source_end_line": 40,
                "summary": "A secret is discovered.",
            },
            {
                "episode_number": 2,
                "title": "The Secret",
                "source_start_line": 41,
                "source_end_line": 85,
                "summary": "The secret changes everything.",
            },
            {
                "episode_number": 3,
                "title": "The Revelation",
                "source_start_line": 86,
                "source_end_line": 120,
                "summary": "The truth is revealed.",
            },
        ]

    def test_registers_complete_episode_plan(self):
        from studio.series_manager import register_episode_plan

        episodes = register_episode_plan(
            self.db_path,
            self.story_id,
            self.valid_plan(),
            source_line_count=120,
        )

        self.assertEqual(len(episodes), 3)
        self.assertEqual(
            [item["episode_code"] for item in episodes],
            [
                "STORY-0001-E001",
                "STORY-0001-E002",
                "STORY-0001-E003",
            ],
        )

    def test_rejects_episode_number_gap(self):
        from studio.series_manager import register_episode_plan

        plan = self.valid_plan()
        plan[1]["episode_number"] = 3

        with self.assertRaises(ValueError):
            register_episode_plan(
                self.db_path,
                self.story_id,
                plan,
                source_line_count=120,
            )

        self.assertEqual(
            list_episodes(self.db_path, self.story_id),
            [],
        )

    def test_rejects_overlapping_source_ranges(self):
        from studio.series_manager import register_episode_plan

        plan = self.valid_plan()
        plan[1]["source_start_line"] = 40

        with self.assertRaises(ValueError):
            register_episode_plan(
                self.db_path,
                self.story_id,
                plan,
                source_line_count=120,
            )

        self.assertEqual(
            list_episodes(self.db_path, self.story_id),
            [],
        )

    def test_rejects_incomplete_source_coverage(self):
        from studio.series_manager import register_episode_plan

        plan = self.valid_plan()
        plan[-1]["source_end_line"] = 119

        with self.assertRaises(ValueError):
            register_episode_plan(
                self.db_path,
                self.story_id,
                plan,
                source_line_count=120,
            )

        self.assertEqual(
            list_episodes(self.db_path, self.story_id),
            [],
        )

    def test_rejects_wrong_episode_count(self):
        from studio.series_manager import register_episode_plan

        plan = self.valid_plan()[:2]

        with self.assertRaises(ValueError):
            register_episode_plan(
                self.db_path,
                self.story_id,
                plan,
                source_line_count=120,
            )

        self.assertEqual(
            list_episodes(self.db_path, self.story_id),
            [],
        )

    def test_saves_story_document_paths(self):
        from studio.series_manager import set_story_documents

        updated = set_story_documents(
            self.db_path,
            self.story_id,
            master_story_path="artifacts/stories/master.md",
            series_bible_path="artifacts/stories/bible.md",
        )

        self.assertEqual(
            updated["master_story_path"],
            "artifacts/stories/master.md",
        )
        self.assertEqual(
            updated["series_bible_path"],
            "artifacts/stories/bible.md",
        )

        updated = set_story_documents(
            self.db_path,
            self.story_id,
            master_story_path="artifacts/stories/master-v2.md",
        )

        self.assertEqual(
            updated["master_story_path"],
            "artifacts/stories/master-v2.md",
        )
        self.assertEqual(
            updated["series_bible_path"],
            "artifacts/stories/bible.md",
        )
