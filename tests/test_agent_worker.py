import tempfile
import unittest
from pathlib import Path

from studio.db import init_db
from studio.task_manager import create_task, get_task
from studio.agent_worker import run_once


class AgentWorkerTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "data" / "test.db"

        init_db(str(self.db_path))

        self.thinker_id = 2

    def tearDown(self):
        self.temp.cleanup()

    def create_creative_task(self, task_type="creative_development"):
        return create_task(
            db_path=str(self.db_path),
            task_type=task_type,
            title="Test creative project",
            description="Create a short test story.",
            payload={"category": "Cartoon"},
            assigned_agent_id=self.thinker_id,
        )

    def test_worker_completes_task_and_saves_artifact(self):
        task_id = self.create_creative_task()

        def fake_handler(task):
            return "# Test Story\n\nA genuinely test-generated result."

        result = run_once(
            str(self.db_path),
            self.thinker_id,
            handlers={"creative_development": fake_handler},
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["task_id"], task_id)

        task = get_task(str(self.db_path), task_id)
        self.assertEqual(task["status"], "completed")

        artifact = Path(result["artifact_path"])
        self.assertTrue(artifact.exists())
        self.assertIn("Test Story", artifact.read_text())

        self.assertTrue(task["result"]["artifact_id"])

    def test_worker_does_not_claim_unsupported_task(self):
        task_id = self.create_creative_task(task_type="publishing")

        result = run_once(
            str(self.db_path),
            self.thinker_id,
            handlers={"creative_development": lambda task: "unused"},
        )

        self.assertEqual(result["status"], "idle")
        self.assertEqual(get_task(str(self.db_path), task_id)["status"], "pending")

    def test_worker_handles_task_failure(self):
        task_id = self.create_creative_task()

        def broken_handler(task):
            raise RuntimeError("Simulated handler failure")

        result = run_once(
            str(self.db_path),
            self.thinker_id,
            handlers={"creative_development": broken_handler},
        )

        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["retry_count"], 1)
        self.assertEqual(get_task(str(self.db_path), task_id)["status"], "pending")

    def test_paused_agent_cannot_execute(self):
        with __import__("sqlite3").connect(self.db_path) as conn:
            conn.execute(
                "UPDATE agents SET status='paused' WHERE id=?",
                (self.thinker_id,),
            )

        with self.assertRaises(ValueError):
            run_once(
                str(self.db_path),
                self.thinker_id,
                handlers={"creative_development": lambda task: "unused"},
            )


if __name__ == "__main__":
    unittest.main()
