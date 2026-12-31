import tempfile
import unittest
from pathlib import Path

from studio.db import init_db, connect
from studio.task_manager import (
    create_task,
    claim_task,
    complete_task,
    fail_task,
    get_task,
    list_tasks,
    add_artifact,
    heartbeat,
    renew_task_lease,
)


class TaskManagerTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.temp_dir.name) / "test_studio.db")
        init_db(self.db_path)

        with connect(self.db_path) as conn:
            self.agent_id = conn.execute(
                "SELECT id FROM agents WHERE name='CEO Agent'"
            ).fetchone()["id"]

            self.paused_agent_id = conn.execute(
                "SELECT id FROM agents WHERE name='Video Producer'"
            ).fetchone()["id"]

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_existing_agents_are_preserved(self):
        with connect(self.db_path) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM agents"
            ).fetchone()[0]

        self.assertEqual(count, 7)

    def test_create_and_claim_task(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Test task",
            payload={"message": "Hello studio"},
            priority=80,
        )

        task = claim_task(self.db_path, self.agent_id)

        self.assertEqual(task["id"], task_id)
        self.assertEqual(task["status"], "in_progress")
        self.assertEqual(task["payload"]["message"], "Hello studio")

    def test_worker_can_claim_only_the_requested_task(self):
        first_id = create_task(
            self.db_path, task_type="test", title="Older task", priority=90
        )
        requested_id = create_task(
            self.db_path, task_type="test", title="Requested task", priority=50
        )
        claimed = claim_task(
            self.db_path, self.agent_id, task_id=requested_id
        )
        self.assertEqual(claimed["id"], requested_id)
        self.assertEqual(get_task(self.db_path, first_id)["status"], "pending")

    def test_paused_agent_cannot_claim(self):
        create_task(
            self.db_path,
            task_type="test",
            title="Paused agent test",
        )

        with self.assertRaises(ValueError):
            claim_task(self.db_path, self.paused_agent_id)

    def test_task_completion(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Completion test",
        )

        claim_task(self.db_path, self.agent_id)

        result = complete_task(
            self.db_path,
            task_id,
            self.agent_id,
            {"message": "Execution verified"},
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            result["result"]["message"],
            "Execution verified",
        )

    def test_retry_limit(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Retry test",
            max_retries=1,
        )

        claim_task(self.db_path, self.agent_id)

        first = fail_task(
            self.db_path,
            task_id,
            self.agent_id,
            "Temporary test failure",
            retryable=True,
        )

        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["retry_count"], 1)

        claim_task(self.db_path, self.agent_id)

        second = fail_task(
            self.db_path,
            task_id,
            self.agent_id,
            "Second test failure",
            retryable=True,
        )

        self.assertEqual(second["status"], "failed")
        self.assertEqual(second["retry_count"], 2)

    def test_artifact_and_heartbeat(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Artifact test",
        )

        artifact_id = add_artifact(
            self.db_path,
            artifact_type="test_manifest",
            name="Test manifest",
            file_path="test-output/manifest.json",
            task_id=task_id,
            agent_id=self.agent_id,
            metadata={"mock": True},
        )

        heartbeat_time = heartbeat(
            self.db_path,
            self.agent_id,
            state="idle",
            details="Test heartbeat",
        )

        self.assertGreater(artifact_id, 0)
        self.assertTrue(heartbeat_time)

    def test_task_listing(self):
        create_task(
            self.db_path,
            task_type="test",
            title="Listing test",
        )

        tasks = list_tasks(self.db_path, status="pending")

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["title"], "Listing test")


    def test_expired_lease_can_be_recovered(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Recover after interruption",
            payload={"checkpoint": "batch-2-saved"},
        )

        first_claim = claim_task(self.db_path, self.agent_id)
        self.assertEqual(first_claim["id"], task_id)

        with connect(self.db_path) as conn:
            conn.execute(
                "UPDATE tasks SET lease_until=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task_id),
            )
            conn.commit()

        recovered = claim_task(self.db_path, self.agent_id)

        self.assertEqual(recovered["id"], task_id)
        self.assertEqual(recovered["status"], "in_progress")
        self.assertEqual(recovered["payload"]["checkpoint"], "batch-2-saved")
        self.assertEqual(recovered["retry_count"], 0)

        with connect(self.db_path) as conn:
            events = conn.execute(
                """
                SELECT event FROM agent_logs
                WHERE task_id=? ORDER BY id
                """,
                (task_id,),
            ).fetchall()

        self.assertIn(
            "task_lease_reclaimed",
            [row["event"] for row in events],
        )

    def test_active_lease_cannot_be_claimed_twice(self):
        create_task(
            self.db_path,
            task_type="test",
            title="Still running",
        )

        first = claim_task(self.db_path, self.agent_id)
        self.assertIsNotNone(first)

        second = claim_task(self.db_path, self.agent_id)
        self.assertIsNone(second)

    def test_active_task_lease_can_be_renewed(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Long-running task",
        )

        claim_task(self.db_path, self.agent_id)
        renewed = renew_task_lease(
            self.db_path,
            task_id,
            self.agent_id,
            lease_seconds=600,
        )

        self.assertEqual(renewed["status"], "in_progress")
        self.assertTrue(renewed["lease_until"])

    def test_expired_lease_cannot_be_renewed(self):
        task_id = create_task(
            self.db_path,
            task_type="test",
            title="Expired task",
        )

        claim_task(self.db_path, self.agent_id)

        with connect(self.db_path) as conn:
            conn.execute(
                "UPDATE tasks SET lease_until=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task_id),
            )
            conn.commit()

        with self.assertRaises(ValueError):
            renew_task_lease(
                self.db_path,
                task_id,
                self.agent_id,
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
