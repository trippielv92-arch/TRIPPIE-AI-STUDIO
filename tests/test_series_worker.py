import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio.db import init_db, connect
from studio.task_manager import create_task, get_task
from studio.series_manager import get_story
from studio.series_worker import (
    _extract_json,
    validate_series_plan,
    series_planning_handler,
    run_once,
)


def sample_plan():
    return {
        "premise": "A young inventor discovers a hidden world beneath her city.",
        "genre": "Fantasy adventure",
        "tone": "Hopeful and suspenseful",
        "visual_style": "Cinematic colourful animation",
        "series_bible": (
            "# Series Bible\n\n"
            "A story about courage, friendship and discovery."
        ),
        "episodes": [
            {
                "number": 1,
                "title": "The Hidden Door",
                "summary": (
                    "A young inventor discovers a mysterious door beneath "
                    "her city and meets a stranger who knows her family."
                ),
            },
            {
                "number": 2,
                "title": "The Forgotten Map",
                "summary": (
                    "The inventor follows an ancient map into the hidden "
                    "world and discovers that someone is tracking her."
                ),
            },
        ],
    }


class SeriesPlanValidationTests(unittest.TestCase):

    def test_extracts_plain_json(self):
        result = _extract_json(json.dumps(sample_plan()))
        self.assertEqual(result["genre"], "Fantasy adventure")

    def test_extracts_json_from_code_fence(self):
        content = "```json\n" + json.dumps(sample_plan()) + "\n```"
        result = _extract_json(content)
        self.assertEqual(len(result["episodes"]), 2)

    def test_rejects_invalid_json(self):
        with self.assertRaises(ValueError):
            _extract_json("{not valid json}")

    def test_rejects_wrong_episode_count(self):
        with self.assertRaises(ValueError):
            validate_series_plan(sample_plan(), 3)

    def test_rejects_episode_number_gap(self):
        plan = sample_plan()
        plan["episodes"][1]["number"] = 3

        with self.assertRaises(ValueError):
            validate_series_plan(plan, 2)

    def test_rejects_short_episode_summary(self):
        plan = sample_plan()
        plan["episodes"][0]["summary"] = "Too short."

        with self.assertRaises(ValueError):
            validate_series_plan(plan, 2)

    def test_accepts_valid_plan(self):
        result = validate_series_plan(sample_plan(), 2)

        self.assertEqual(len(result["episodes"]), 2)
        self.assertEqual(result["episodes"][0]["number"], 1)


class SeriesPlanningHandlerTests(unittest.TestCase):

    @patch("studio.series_worker.generate_text_verified")
    def test_handler_uses_verified_generation(self, mock_generate):
        mock_generate.return_value = {
            "text": json.dumps(sample_plan()),
            "model": "mock-model",
            "finish_reason": "STOP",
            "usage": {"total_token_count": 500},
        }

        task = {
            "title": "The Hidden World",
            "payload": {
                "title": "The Hidden World",
                "category": "Fantasy",
                "premise": "An inventor discovers a hidden world.",
                "planned_episode_count": 2,
                "requirements": [],
            },
        }

        result = series_planning_handler(task)

        self.assertEqual(result["title"], "The Hidden World")
        self.assertEqual(len(result["episodes"]), 2)
        self.assertEqual(result["generation"]["model"], "mock-model")
        mock_generate.assert_called_once()

    @patch("studio.series_worker.generate_text_verified")
    def test_handler_rejects_unverified_generation(self, mock_generate):
        mock_generate.return_value = {
            "text": json.dumps(sample_plan()),
            "model": "mock-model",
            "finish_reason": "MAX_TOKENS",
            "usage": {},
        }

        task = {
            "title": "The Hidden World",
            "payload": {
                "title": "The Hidden World",
                "category": "Fantasy",
                "premise": "An inventor discovers a hidden world.",
                "planned_episode_count": 2,
            },
        }

        with self.assertRaises(RuntimeError):
            series_planning_handler(task)

    def test_handler_rejects_invalid_episode_count(self):
        task = {
            "title": "The Hidden World",
            "payload": {
                "title": "The Hidden World",
                "category": "Fantasy",
                "premise": "An inventor discovers a hidden world.",
                "planned_episode_count": True,
            },
        }

        with self.assertRaises(ValueError):
            series_planning_handler(task)


class SeriesWorkerLifecycleTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "data" / "test.db"

        init_db(str(self.db_path))
        self.thinker_id = 2

    def tearDown(self):
        self.temp.cleanup()

    def create_task(self):
        return create_task(
            db_path=str(self.db_path),
            task_type="series_planning",
            title="The Hidden World",
            description="Create a two-episode fantasy series plan.",
            payload={
                "title": "The Hidden World",
                "category": "Fantasy",
                "planned_episode_count": 2,
            },
            assigned_agent_id=self.thinker_id,
        )

    def test_worker_saves_story_and_completes_task(self):
        task_id = self.create_task()

        def fake_handler(task):
            plan = sample_plan()
            plan.update({
                "title": "The Hidden World",
                "category": "Fantasy",
                "format": "Episodic",
                "target_audience": "General audience",
                "generation": {
                    "model": "mock-model",
                    "finish_reason": "STOP",
                    "usage": {"total_token_count": 500},
                },
            })
            return plan

        result = run_once(
            str(self.db_path),
            self.thinker_id,
            handlers={"series_planning": fake_handler},
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["task_id"], task_id)
        self.assertEqual(result["episode_count"], 2)
        self.assertEqual(result["story_code"], "STORY-0001")

        task = get_task(str(self.db_path), task_id)
        self.assertEqual(task["status"], "completed")

        story = get_story(str(self.db_path), result["story_id"])
        self.assertEqual(story["title"], "The Hidden World")
        self.assertEqual(story["planned_episode_count"], 2)

        for key in (
            "series_bible_path",
            "roadmap_path",
            "planning_document_path",
        ):
            path = Path(result[key])
            self.assertTrue(path.exists(), f"Missing artifact: {key}")
            self.assertGreater(path.stat().st_size, 0)

        self.assertEqual(len(result["artifact_ids"]), 3)

        with connect(str(self.db_path)) as conn:
            artifact_count = conn.execute(
                "SELECT COUNT(*) FROM artifacts WHERE task_id=?",
                (task_id,),
            ).fetchone()[0]

        self.assertEqual(artifact_count, 3)

    def test_worker_records_handler_failure(self):
        task_id = self.create_task()

        def broken_handler(task):
            raise RuntimeError("Simulated planning failure")

        result = run_once(
            str(self.db_path),
            self.thinker_id,
            handlers={"series_planning": broken_handler},
        )

        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["retry_count"], 1)
        self.assertEqual(
            get_task(str(self.db_path), task_id)["status"],
            "pending",
        )

    def test_worker_does_not_claim_other_task_types(self):
        task_id = create_task(
            db_path=str(self.db_path),
            task_type="publishing",
            title="Publishing task",
            assigned_agent_id=self.thinker_id,
        )

        result = run_once(
            str(self.db_path),
            self.thinker_id,
            handlers={"series_planning": lambda task: sample_plan()},
        )

        self.assertEqual(result["status"], "idle")
        self.assertEqual(
            get_task(str(self.db_path), task_id)["status"],
            "pending",
        )


    @patch("studio.series_worker.generate_text_verified")
    def test_default_worker_resumes_without_regenerating_saved_batches(
        self, mock_generate
    ):
        from studio.series_checkpoints import get_run_for_task, get_batches

        task_id = create_task(
            db_path=str(self.db_path),
            task_type="series_planning",
            title="The Hidden World",
            description="Create a resumable two-episode fantasy series.",
            payload={
                "title": "The Hidden World",
                "category": "Fantasy",
                "premise": "An inventor discovers a hidden world beneath her city.",
                "planned_episode_count": 2,
                "episode_batch_size": 1,
                "requirements": [],
            },
            assigned_agent_id=self.thinker_id,
            max_retries=2,
        )

        bible = (
            "# The Hidden World Bible\n\n"
            "The story follows a determined young inventor who discovers "
            "an ancient hidden civilization beneath her city. The world "
            "contains distinct regions, unusual technology, competing "
            "families, ancient laws, dangerous secrets and a history that "
            "connects directly to the inventor's family. The central "
            "themes are courage, friendship, responsibility, trust and "
            "the consequences of uncovering forgotten truths. Character "
            "relationships and discoveries must remain consistent across "
            "the complete series."
        )

        bible_response = {
            "text": json.dumps({
                "premise": "An inventor uncovers her family's hidden past.",
                "genre": "Fantasy adventure",
                "tone": "Hopeful and suspenseful",
                "visual_style": "Cinematic colourful animation",
                "series_bible": bible,
            }),
            "model": "mock-model",
            "finish_reason": "STOP",
            "usage": {"total_token_count": 400},
        }

        episode_one_response = {
            "text": json.dumps({
                "episodes": [{
                    "number": 1,
                    "title": "The Hidden Door",
                    "summary": (
                        "The young inventor discovers a concealed entrance "
                        "beneath the city and encounters a stranger who "
                        "recognizes an important symbol from her family."
                    ),
                }]
            }),
            "model": "mock-model",
            "finish_reason": "STOP",
            "usage": {"total_token_count": 150},
        }

        episode_two_response = {
            "text": json.dumps({
                "episodes": [{
                    "number": 2,
                    "title": "The Forgotten Map",
                    "summary": (
                        "Following the stranger's warning, the inventor "
                        "deciphers an ancient map and discovers that a "
                        "powerful group is searching for the same secret."
                    ),
                }]
            }),
            "model": "mock-model",
            "finish_reason": "STOP",
            "usage": {"total_token_count": 150},
        }

        mock_generate.side_effect = [
            bible_response,
            episode_one_response,
            RuntimeError("Simulated temporary interruption"),
        ]

        first_attempt = run_once(str(self.db_path), self.thinker_id)

        self.assertEqual(first_attempt["status"], "pending")
        self.assertEqual(first_attempt["retry_count"], 1)
        self.assertEqual(mock_generate.call_count, 3)

        checkpoint = get_run_for_task(str(self.db_path), task_id)

        self.assertIsNotNone(checkpoint)
        self.assertTrue(checkpoint["bible"])
        self.assertEqual(
            checkpoint["generation"]["bible_metadata"]["genre"],
            "Fantasy adventure",
        )

        saved_batches = get_batches(
            str(self.db_path),
            checkpoint["id"],
        )

        self.assertEqual(saved_batches[0]["status"], "completed")
        self.assertEqual(saved_batches[1]["status"], "pending")

        # Retry should generate only the unfinished second episode.
        mock_generate.side_effect = [episode_two_response]

        second_attempt = run_once(str(self.db_path), self.thinker_id)

        self.assertEqual(second_attempt["status"], "completed")
        self.assertEqual(second_attempt["task_id"], task_id)
        self.assertEqual(second_attempt["episode_count"], 2)

        # Three calls before failure, one call after recovery.
        self.assertEqual(mock_generate.call_count, 4)

        final_task = get_task(str(self.db_path), task_id)
        self.assertEqual(final_task["status"], "completed")
        self.assertEqual(final_task["retry_count"], 1)

        story = get_story(str(self.db_path), second_attempt["story_id"])

        self.assertEqual(story["metadata"]["genre"], "Fantasy adventure")
        self.assertEqual(story["metadata"]["tone"], "Hopeful and suspenseful")
        self.assertEqual(
            story["metadata"]["visual_style"],
            "Cinematic colourful animation",
        )

        with connect(str(self.db_path)) as conn:
            story_count = conn.execute(
                "SELECT COUNT(*) FROM stories"
            ).fetchone()[0]

            artifact_count = conn.execute(
                "SELECT COUNT(*) FROM artifacts WHERE task_id=?",
                (task_id,),
            ).fetchone()[0]

        self.assertEqual(story_count, 1)
        self.assertEqual(artifact_count, 3)
        self.assertEqual(len(second_attempt["artifact_ids"]), 3)

    @patch("studio.series_worker.generate_text_verified")
    def test_default_worker_completes_all_batches(self, mock_generate):
        create_task(
            db_path=str(self.db_path),
            task_type="series_planning",
            title="The Hidden World",
            payload={
                "title": "The Hidden World",
                "category": "Fantasy",
                "premise": "An inventor discovers a hidden world.",
                "planned_episode_count": 2,
                "episode_batch_size": 2,
            },
            assigned_agent_id=self.thinker_id,
        )

        bible = (
            "# Complete Bible\n\n"
            "A detailed fictional world with consistent characters, "
            "locations, history, motivations, relationships, conflicts, "
            "world rules, long-term character arcs and a coherent ending. "
            "The story explores courage, responsibility and discovery."
        )

        mock_generate.side_effect = [
            {
                "text": json.dumps({
                    "premise": "An inventor discovers a hidden world.",
                    "genre": "Fantasy",
                    "tone": "Adventure",
                    "visual_style": "Cinematic animation",
                    "series_bible": bible,
                }),
                "model": "mock-model",
                "finish_reason": "STOP",
                "usage": {},
            },
            {
                "text": json.dumps({
                    "episodes": [
                        {
                            "number": 1,
                            "title": "The Hidden Door",
                            "summary": (
                                "An inventor discovers a mysterious entrance "
                                "and learns that her family guards its secret."
                            ),
                        },
                        {
                            "number": 2,
                            "title": "The First Journey",
                            "summary": (
                                "The inventor enters the hidden world and "
                                "discovers a danger threatening its people."
                            ),
                        },
                    ]
                }),
                "model": "mock-model",
                "finish_reason": "STOP",
                "usage": {},
            },
        ]

        result = run_once(str(self.db_path), self.thinker_id)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["episode_count"], 2)
        self.assertEqual(mock_generate.call_count, 2)

        self.assertTrue(Path(result["series_bible_path"]).is_file())
        self.assertTrue(Path(result["roadmap_path"]).is_file())
        self.assertTrue(Path(result["planning_document_path"]).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
