import unittest

from studio.audio_assembler import AudioAssemblyError, dialogue_start_times


class DialogueTimelineTests(unittest.TestCase):
    def setUp(self):
        self.timeline = [
            {"scene_number": 1, "start_seconds": 0.0, "duration_seconds": 5.0},
            {"scene_number": 2, "start_seconds": 5.0, "duration_seconds": 3.0},
            {"scene_number": 3, "start_seconds": 8.0, "duration_seconds": 4.0},
        ]

    def test_scene_relative_dialogue_offsets_become_episode_offsets(self):
        result = dialogue_start_times(
            self.timeline,
            [
                {"scene_number": 1, "offset_seconds": 1.25, "gain": 1.0},
                {"scene_number": 2, "offset_seconds": 0.5, "gain": 0.8},
                {"scene_number": 3, "offset_seconds": 2.0},
            ],
        )
        self.assertEqual(
            [item["start_seconds"] for item in result],
            [1.25, 5.5, 10.0],
        )
        self.assertEqual(result[1]["gain"], 0.8)

    def test_dialogue_cannot_reference_unknown_scene(self):
        with self.assertRaises(AudioAssemblyError):
            dialogue_start_times(
                self.timeline,
                [{"scene_number": 9, "offset_seconds": 0.2}],
            )

    def test_dialogue_offset_must_be_inside_scene_duration(self):
        for offset in (-0.1, 5.0):
            with self.subTest(offset=offset):
                with self.assertRaises(AudioAssemblyError):
                    dialogue_start_times(
                        self.timeline,
                        [{"scene_number": 1, "offset_seconds": offset}],
                    )

    def test_invalid_or_duplicate_scene_timeline_is_rejected(self):
        duplicate = self.timeline + [self.timeline[0]]
        with self.assertRaises(AudioAssemblyError):
            dialogue_start_times(
                duplicate,
                [{"scene_number": 1, "offset_seconds": 1.0}],
            )

    def test_missing_timing_records_are_rejected(self):
        with self.assertRaises(AudioAssemblyError):
            dialogue_start_times(self.timeline, [])


if __name__ == "__main__":
    unittest.main()
