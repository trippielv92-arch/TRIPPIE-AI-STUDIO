import tempfile
import unittest
from pathlib import Path

from studio.db import init_db, connect
from studio.task_manager import create_task, get_task
from studio.agent_worker import run_once as run_thinker
from studio.qa_worker import run_once as run_qa


class CreativeQATests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = str(self.root / "data" / "test.db")
        init_db(self.db_path)

        with connect(self.db_path) as conn:
            self.thinker_id = conn.execute(
                "SELECT id FROM agents WHERE name='Thinker Agent'"
            ).fetchone()["id"]

            self.qa_id = conn.execute(
                "SELECT id FROM agents WHERE name='Marketing & QA'"
            ).fetchone()["id"]

    def tearDown(self):
        self.temp.cleanup()

    def create_source(self):
        task_id = create_task(
            self.db_path,
            task_type="creative_development",
            title="QA Test Story",
            description="Write a short story.",
            payload={
                "category": "Drama",
                "requirements": ["Use direct dialogue", "Include a cliffhanger"],
            },
            assigned_agent_id=self.thinker_id,
            max_retries=0,
        )

        result = run_thinker(
            self.db_path,
            self.thinker_id,
            handlers={
                "creative_development": lambda task:
                    "# QA Test Story\n\n"
                    "MAYA: We have to leave.\n\n"
                    "A shadow appeared behind the door."
            },
        )

        self.assertEqual(result["status"], "completed")
        return task_id

    def create_qa_task(self, source_task_id):
        return create_task(
            self.db_path,
            task_type="creative_qa",
            title="Review QA Test Story",
            description="Inspect the completed creative document.",
            payload={"source_task_id": source_task_id},
            assigned_agent_id=self.qa_id,
            max_retries=0,
        )

    def test_qa_passes_and_creates_report(self):
        source_id = self.create_source()
        qa_id = self.create_qa_task(source_id)

        report = {
            "decision": "pass",
            "summary": "The document meets the test requirements.",
            "checks": [
                {
                    "criterion": "Direct dialogue",
                    "status": "pass",
                    "evidence": "MAYA speaks directly.",
                },
            ],
            "issues": [],
        }

        result = run_qa(
            self.db_path,
            self.qa_id,
            handler=lambda task: report,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["decision"], "pass")
        self.assertIsNone(result["revision_task_id"])
        self.assertTrue(Path(result["report_path"]).is_file())
        self.assertEqual(get_task(self.db_path, qa_id)["status"], "completed")

    def test_qa_rejection_creates_thinker_revision(self):
        source_id = self.create_source()
        qa_id = self.create_qa_task(source_id)

        report = {
            "decision": "pass",
            "summary": "The story needs substantial corrections.",
            "checks": [
                {
                    "criterion": "Character continuity",
                    "status": "fail",
                    "evidence": "The character's occupation changes.",
                },
            ],
            "issues": [
                {
                    "severity": "major",
                    "description": "Character occupation is inconsistent.",
                    "suggested_fix": "Use one consistent occupation.",
                },
            ],
        }

        result = run_qa(
            self.db_path,
            self.qa_id,
            handler=lambda task: report,
        )

        self.assertEqual(result["decision"], "revise")
        self.assertIsNotNone(result["revision_task_id"])

        revision = get_task(self.db_path, result["revision_task_id"])

        self.assertEqual(revision["status"], "pending")
        self.assertEqual(revision["assigned_agent_id"], self.thinker_id)
        self.assertIn("revision_request", revision["payload"])
        self.assertIn(
            "previous_draft",
            revision["payload"]["revision_request"],
        )

        self.assertEqual(get_task(self.db_path, qa_id)["status"], "completed")

    def test_qa_cannot_be_run_by_thinker(self):
        with self.assertRaises(ValueError):
            run_qa(self.db_path, self.thinker_id)

    def test_paused_qa_agent_cannot_execute(self):
        with connect(self.db_path) as conn:
            conn.execute(
                "UPDATE agents SET status='paused' WHERE id=?",
                (self.qa_id,),
            )

        with self.assertRaises(ValueError):
            run_qa(self.db_path, self.qa_id)

    def test_invalid_report_fails_safely(self):
        source_id = self.create_source()
        qa_id = self.create_qa_task(source_id)

        result = run_qa(
            self.db_path,
            self.qa_id,
            handler=lambda task: {"decision": "maybe"},
        )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(get_task(self.db_path, qa_id)["status"], "failed")


if __name__ == "__main__":
    unittest.main(verbosity=2)
