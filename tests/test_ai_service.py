import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

from studio.ai_service import (
    GenerationError,
    generate_text,
    generate_text_verified,
)


def fake_response(
    text="A complete story.",
    finish_reason="STOP",
    candidates=True,
):
    candidate_list = (
        [SimpleNamespace(
            finish_reason=finish_reason,
            finish_message=None,
        )]
        if candidates else []
    )

    usage = SimpleNamespace(
        prompt_token_count=100,
        candidates_token_count=200,
        thoughts_token_count=10,
        total_token_count=310,
    )

    return SimpleNamespace(
        text=text,
        candidates=candidate_list,
        usage_metadata=usage,
    )


class TestVerifiedGeneration(unittest.TestCase):

    def setUp(self):
        self.client = Mock()
        self.generate = self.client.models.generate_content

    @patch("studio.ai_service.get_client")
    def test_accepts_successful_generation(self, get_client):
        get_client.return_value = self.client
        self.generate.return_value = fake_response()

        result = generate_text_verified(
            "Write a story.",
            "You are a storyteller.",
        )

        self.assertEqual(result["text"], "A complete story.")
        self.assertEqual(result["finish_reason"], "STOP")
        self.assertIn("total_token_count", result["usage"])

    @patch("studio.ai_service.get_client")
    def test_rejects_max_tokens_without_fallback(self, get_client):
        get_client.return_value = self.client
        self.generate.return_value = fake_response(
            text="An incomplete story...",
            finish_reason="MAX_TOKENS",
        )

        with self.assertRaises(GenerationError) as context:
            generate_text_verified("Write a story.", "Instructions.")

        self.assertEqual(context.exception.finish_reason, "MAX_TOKENS")
        self.generate.assert_called_once()

    @patch("studio.ai_service.get_client")
    def test_rejects_safety_block_without_fallback(self, get_client):
        get_client.return_value = self.client
        self.generate.return_value = fake_response(
            text="",
            finish_reason="SAFETY",
        )

        with self.assertRaises(GenerationError) as context:
            generate_text_verified("Write a story.", "Instructions.")

        self.assertEqual(context.exception.finish_reason, "SAFETY")
        self.generate.assert_called_once()

    @patch("studio.ai_service.get_client")
    def test_rejects_missing_candidates(self, get_client):
        get_client.return_value = self.client
        self.generate.return_value = fake_response(candidates=False)

        with self.assertRaises(GenerationError):
            generate_text_verified("Write a story.", "Instructions.")

    @patch("studio.ai_service.get_client")
    def test_rejects_empty_text(self, get_client):
        get_client.return_value = self.client
        self.generate.return_value = fake_response(text="   ")

        with self.assertRaises(GenerationError):
            generate_text_verified("Write a story.", "Instructions.")

    @patch("studio.ai_service.get_client")
    def test_legacy_function_still_returns_string(self, get_client):
        get_client.return_value = self.client
        self.generate.return_value = fake_response()

        result = generate_text("Write a story.", "Instructions.")

        self.assertIsInstance(result, str)
        self.assertEqual(result, "A complete story.")

    def test_rejects_empty_prompt(self):
        with self.assertRaises(ValueError):
            generate_text_verified("", "Instructions.")

    def test_rejects_empty_system_instruction(self):
        with self.assertRaises(ValueError):
            generate_text_verified("Write a story.", "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
