"""Unit tests for multimodal QC report validation and correction decisions."""

import json
import unittest

from studio.video_qc_worker import _parse_json, _validate_report_object


class FakeResponse:
    def __init__(self, value):
        self.text = value


class VideoQCWorkerTests(unittest.TestCase):
    def report(self):
        return {
            "decision": "pass",
            "summary": "Sampled video and audio meet the configured checks.",
            "checks": [
                {"criterion": "Visual continuity", "status": "pass", "evidence": "Lead character appearance is consistent in supplied frames."},
                {"criterion": "Audio quality", "status": "pass", "evidence": "Sampled dialogue is intelligible."},
            ],
            "issues": [],
            "coverage": {
                "sampled_frames": 8,
                "sampled_audio_segments": 3,
                "limitations": ["Sparse samples cannot prove perfect lip sync."],
            },
        }

    def test_valid_multimodal_report_is_accepted(self):
        parsed = _parse_json(FakeResponse(json.dumps(self.report())))
        self.assertEqual(parsed["decision"], "pass")
        self.assertEqual(len(parsed["checks"]), 2)

    def test_failed_check_forces_rejection_even_if_model_says_pass(self):
        report = self.report()
        report["checks"][1]["status"] = "fail"
        parsed = _validate_report_object(report)
        self.assertEqual(parsed["decision"], "revise")

    def test_major_issue_forces_rejection(self):
        report = self.report()
        report["issues"] = [{
            "severity": "major",
            "description": "Character design changes across scenes.",
            "suggested_fix": "Regenerate inconsistent scenes.",
        }]
        parsed = _validate_report_object(report)
        self.assertEqual(parsed["decision"], "revise")

    def test_empty_or_invalid_json_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid JSON"):
            _parse_json(FakeResponse("not json"))

    def test_report_without_coverage_is_rejected(self):
        report = self.report()
        del report["coverage"]
        with self.assertRaisesRegex(ValueError, "inspection coverage"):
            _validate_report_object(report)

    def test_report_cannot_omit_evidence_checks(self):
        report = self.report()
        report["checks"] = []
        with self.assertRaisesRegex(ValueError, "evidence-backed checks"):
            _validate_report_object(report)


if __name__ == "__main__":
    unittest.main()
