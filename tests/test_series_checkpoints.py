import sqlite3
import tempfile
import unittest
from pathlib import Path

from studio.db import init_db
from studio.task_manager import create_task
from studio.series_manager import create_story
from studio.series_checkpoints import (
    create_or_get_run,
    get_run,
    get_run_for_task,
    attach_story,
    create_story_for_run,
    save_bible,
    get_batches,
    save_episode_batch,
    next_pending_batch,
    mark_roadmap_complete,
)


def episodes(start, end):
    return [
        {
            "number": number,
            "title": f"Episode {number}",
            "summary": (
                f"Episode {number} follows the main characters through "
                "a new challenge that changes their plans and raises "
                "the stakes for the next part of the story."
            ),
        }
        for number in range(start, end + 1)
    ]


class SeriesCheckpointTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "data" / "test.db"

        init_db(str(self.db_path))

        self.task_id = create_task(
            db_path=str(self.db_path),
            task_type="series_planning",
            title="Checkpoint test series",
            assigned_agent_id=2,
            payload={"planned_episode_count": 7},
        )

    def tearDown(self):
        self.temp.cleanup()

    def create_run(self):
        return create_or_get_run(
            str(self.db_path),
            self.task_id,
            episode_count=7,
            batch_size=3,
            planning_metadata={"title": "Checkpoint test series"},
        )

    def test_creates_batches_with_exact_episode_ranges(self):
        run = self.create_run()
        batches = get_batches(str(self.db_path), run["id"])

        self.assertEqual(
            [
                (item["first_episode"], item["last_episode"])
                for item in batches
            ],
            [(1, 3), (4, 6), (7, 7)],
        )

    def test_run_creation_is_idempotent(self):
        first = self.create_run()
        second = self.create_run()

        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            get_run_for_task(str(self.db_path), self.task_id)["id"],
            first["id"],
        )

    def test_existing_run_rejects_changed_batch_settings(self):
        self.create_run()

        with self.assertRaises(ValueError):
            create_or_get_run(
                str(self.db_path),
                self.task_id,
                episode_count=7,
                batch_size=5,
            )

    def test_rejects_invalid_batch_size(self):
        with self.assertRaises(ValueError):
            create_or_get_run(
                str(self.db_path),
                self.task_id,
                episode_count=7,
                batch_size=0,
            )

    def test_bible_is_saved_and_cannot_be_silently_replaced(self):
        run = self.create_run()

        saved = save_bible(
            str(self.db_path),
            run["id"],
            "# Series Bible\n\nThe original story bible.",
            generation={"model": "mock-model"},
        )

        self.assertEqual(saved["status"], "bible_saved")
        self.assertEqual(
            saved["bible"],
            "# Series Bible\n\nThe original story bible.",
        )

        with self.assertRaises(ValueError):
            save_bible(
                str(self.db_path),
                run["id"],
                "# Different Bible",
            )

    def test_batch_save_advances_to_next_pending_batch(self):
        run = self.create_run()
        save_bible(str(self.db_path), run["id"], "# Bible")

        first = save_episode_batch(
            str(self.db_path),
            run["id"],
            0,
            episodes(1, 3),
            generation={"model": "mock-model"},
        )

        self.assertEqual(first[0]["status"], "completed")

        pending = next_pending_batch(str(self.db_path), run["id"])
        self.assertEqual(pending["batch_number"], 1)
        self.assertEqual(pending["first_episode"], 4)

    def test_completed_batch_can_be_retried_idempotently(self):
        run = self.create_run()
        save_bible(str(self.db_path), run["id"], "# Bible")

        first = save_episode_batch(
            str(self.db_path),
            run["id"],
            0,
            episodes(1, 3),
        )

        second = save_episode_batch(
            str(self.db_path),
            run["id"],
            0,
            episodes(1, 3),
        )

        self.assertEqual(first[0]["content_hash"], second[0]["content_hash"])

    def test_completed_batch_rejects_different_content(self):
        run = self.create_run()
        save_bible(str(self.db_path), run["id"], "# Bible")

        save_episode_batch(
            str(self.db_path),
            run["id"],
            0,
            episodes(1, 3),
        )

        changed = episodes(1, 3)
        changed[0]["title"] = "Changed episode title"

        with self.assertRaises(ValueError):
            save_episode_batch(
                str(self.db_path),
                run["id"],
                0,
                changed,
            )

    def test_batch_rejects_wrong_episode_range(self):
        run = self.create_run()

        with self.assertRaises(ValueError):
            save_episode_batch(
                str(self.db_path),
                run["id"],
                0,
                episodes(2, 4),
            )

    def test_roadmap_cannot_complete_without_bible(self):
        run = self.create_run()

        for number, start, end in (
            (0, 1, 3),
            (1, 4, 6),
            (2, 7, 7),
        ):
            save_episode_batch(
                str(self.db_path),
                run["id"],
                number,
                episodes(start, end),
            )

        with self.assertRaises(ValueError):
            mark_roadmap_complete(str(self.db_path), run["id"])

    def test_roadmap_cannot_complete_with_missing_batch(self):
        run = self.create_run()
        save_bible(str(self.db_path), run["id"], "# Bible")

        save_episode_batch(
            str(self.db_path),
            run["id"],
            0,
            episodes(1, 3),
        )

        with self.assertRaises(ValueError):
            mark_roadmap_complete(str(self.db_path), run["id"])

    def test_complete_roadmap_requires_every_episode_batch(self):
        run = self.create_run()
        save_bible(str(self.db_path), run["id"], "# Bible")

        save_episode_batch(
            str(self.db_path), run["id"], 0, episodes(1, 3)
        )
        save_episode_batch(
            str(self.db_path), run["id"], 1, episodes(4, 6)
        )
        save_episode_batch(
            str(self.db_path), run["id"], 2, episodes(7, 7)
        )

        completed = mark_roadmap_complete(
            str(self.db_path),
            run["id"],
        )

        self.assertEqual(completed["status"], "roadmap_complete")
        self.assertIsNone(next_pending_batch(str(self.db_path), run["id"]))

    def test_story_can_be_attached_only_once(self):
        run = self.create_run()

        first_story = create_story(
            str(self.db_path),
            "Checkpoint story",
            "Fantasy",
            7,
        )

        second_story = create_story(
            str(self.db_path),
            "Another story",
            "Fantasy",
            7,
        )

        attached = attach_story(
            str(self.db_path),
            run["id"],
            first_story["id"],
        )

        self.assertEqual(attached["story_id"], first_story["id"])

        with self.assertRaises(ValueError):
            attach_story(
                str(self.db_path),
                run["id"],
                second_story["id"],
            )


    def test_create_story_for_run_atomically_attaches_story(self):
        run = self.create_run()

        story = create_story_for_run(
            str(self.db_path),
            run["id"],
            title="Atomic checkpoint story",
            category="Fantasy",
            episode_count=7,
            series_format="episodic",
            target_audience="General audience",
            metadata={"premise": "A hidden kingdom."},
        )

        refreshed_run = get_run(str(self.db_path), run["id"])

        self.assertIsNotNone(story)
        self.assertEqual(story["title"], "Atomic checkpoint story")
        self.assertEqual(story["planned_episode_count"], 7)
        self.assertEqual(refreshed_run["story_id"], story["id"])

    def test_create_story_for_run_retry_does_not_duplicate_story(self):
        run = self.create_run()

        first = create_story_for_run(
            str(self.db_path),
            run["id"],
            title="Retry-safe story",
            category="Drama",
            episode_count=7,
        )

        second = create_story_for_run(
            str(self.db_path),
            run["id"],
            title="Retry-safe story",
            category="Drama",
            episode_count=7,
        )

        self.assertEqual(first["id"], second["id"])

        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM stories"
            ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_create_story_for_run_rejects_mismatched_episode_count(self):
        run = self.create_run()

        with self.assertRaises(ValueError):
            create_story_for_run(
                str(self.db_path),
                run["id"],
                title="Invalid story",
                category="Drama",
                episode_count=6,
            )

        refreshed_run = get_run(str(self.db_path), run["id"])

        self.assertIsNone(refreshed_run["story_id"])

        with sqlite3.connect(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM stories"
            ).fetchone()[0]

        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
