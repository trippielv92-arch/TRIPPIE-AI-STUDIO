import unittest

from studio.story_engine import validate_master_story, render_master_story
from studio.episode_writer import validate_episode_script, render_episode_script


def master_story():
    return {
        "logline": "A young inventor uncovers a hidden city beneath her home.",
        "beginning": "Mara discovers a sealed entrance and learns her family protected it.",
        "middle": "She must unite rival communities before the city's power source fails.",
        "ending": "Mara restores the city and exposes the truth, while choosing a new role.",
        "characters": [{
            "name": "Mara", "story_role": "Protagonist",
            "appearance": "Short dark curls and a brass wrist compass.",
            "personality": "Curious, stubborn and compassionate.",
            "motivation": "Protect her family and the hidden city.",
            "voice_profile": "Warm mid-range voice with quick, thoughtful pacing.",
            "relationships": ["Trusts her grandfather."]
        }],
        "world_rules": ["The city is powered by a shared crystal network."],
        "locations": [{
            "name": "The Under-city",
            "visual_identity": "Terraced stone streets lit by blue crystal lamps.",
            "rules": ["Crystal lamps dim when the network is unstable."]
        }],
        "themes": ["Trust", "Responsibility"],
        "continuity_constraints": ["Mara always wears the brass wrist compass."]
    }


def episode_script():
    scenes = []
    for number in range(1, 5):
        scenes.append({
            "scene_number": number,
            "location": "The Under-city",
            "time_of_day": "Evening",
            "visual_description": "Blue crystal lamps flicker across the stone street.",
            "action": "Mara studies the failing crystal network.",
            "characters_present": ["Mara"],
            "dialogue": [
                {"character": "Mara", "line": f"We have to act before the lights go out, scene {number}.", "delivery": "Urgent"},
                {"character": "Mara", "line": "I will find another way.", "delivery": "Determined"},
                {"character": "Mara", "line": "The compass is pointing below us.", "delivery": "Quiet"}
            ],
            "sound": "A low crystal hum",
            "transition": "Cut"
        })
    return {
        "title": "The Hidden Door",
        "logline": "Mara finds a clue beneath the city.",
        "opening_hook": "A crystal lamp goes dark as the compass begins to glow.",
        "scenes": scenes,
        "cliffhanger": "A voice answers from behind the sealed wall.",
        "continuity_out": {
            "character_states": ["Mara is determined to continue."],
            "unresolved_threads": ["Who is behind the wall?"],
            "new_facts": ["The compass reacts to the hidden door."],
            "forbidden_contradictions": ["The compass remains brass."]
        }
    }


class MasterStoryTests(unittest.TestCase):
    def test_accepts_complete_master_story(self):
        self.assertEqual(len(validate_master_story(master_story())["characters"]), 1)

    def test_rejects_missing_character_appearance(self):
        data = master_story()
        del data["characters"][0]["appearance"]
        with self.assertRaises(ValueError):
            validate_master_story(data)

    def test_rejects_duplicate_character_names(self):
        data = master_story()
        data["characters"].append(dict(data["characters"][0]))
        with self.assertRaises(ValueError):
            validate_master_story(data)

    def test_rejects_missing_world_rules(self):
        data = master_story()
        data["world_rules"] = []
        with self.assertRaises(ValueError):
            validate_master_story(data)

    def test_renders_character_and_world_canon(self):
        rendered = render_master_story("The Hidden World", master_story())
        self.assertIn("## Character Canon", rendered)
        self.assertIn("Mara", rendered)
        self.assertIn("## World Rules", rendered)


class EpisodeScriptTests(unittest.TestCase):
    def test_accepts_complete_dialogue_script(self):
        result = validate_episode_script(episode_script(), "The Hidden Door")
        self.assertEqual(result["dialogue_line_count"], 12)

    def test_rejects_too_few_scenes(self):
        data = episode_script()
        data["scenes"] = data["scenes"][:3]
        with self.assertRaises(ValueError):
            validate_episode_script(data)

    def test_rejects_too_few_dialogue_lines(self):
        data = episode_script()
        data["scenes"][0]["dialogue"] = []
        with self.assertRaises(ValueError):
            validate_episode_script(data)

    def test_rejects_speaker_not_present_in_scene(self):
        data = episode_script()
        data["scenes"][0]["dialogue"][0]["character"] = "Unknown"
        with self.assertRaises(ValueError):
            validate_episode_script(data)

    def test_rejects_nonconsecutive_scene_numbers(self):
        data = episode_script()
        data["scenes"][1]["scene_number"] = 5
        with self.assertRaises(ValueError):
            validate_episode_script(data)

    def test_rejects_wrong_registered_title(self):
        with self.assertRaises(ValueError):
            validate_episode_script(episode_script(), "Different Title")

    def test_rejects_character_outside_master_story_canon(self):
        data = episode_script()
        with self.assertRaises(ValueError):
            validate_episode_script(
                data,
                allowed_characters={"Mara"},
                allowed_locations={"The Under-city"},
            )

    def test_accepts_only_registered_character_and_location(self):
        result = validate_episode_script(
            episode_script(),
            allowed_characters={"Mara"},
            allowed_locations={"The Under-city"},
        )
        self.assertEqual(result["dialogue_line_count"], 12)

    def test_renders_dialogue_and_cliffhanger(self):
        episode = {"episode_number": 1, "title": "The Hidden Door"}
        rendered = render_episode_script("The Hidden World", episode, episode_script())
        self.assertIn("**Mara**", rendered)
        self.assertIn("## Cliffhanger", rendered)
        self.assertIn("## Continuity Out", rendered)


if __name__ == "__main__":
    unittest.main(verbosity=2)
