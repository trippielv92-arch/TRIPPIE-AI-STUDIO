"""Continuity-aware episode script generation for TRIPPIE AI STUDIO."""

import json
import re
from pathlib import Path

from .ai_service import generate_text_verified
from .series_manager import (
    get_story, get_continuity, list_episodes, save_continuity,
    save_episode_script,
)


EPISODE_SCRIPT_INSTRUCTIONS = """
You are the episode screenwriter for TRIPPIE AI STUDIO.
Write a complete production-ready episode using the supplied master-story
canon, episode summary and previous continuity record.

Return JSON only:
{
  "title": "Episode title",
  "logline": "One sentence",
  "opening_hook": "Immediate visual/dramatic hook",
  "scenes": [
    {
      "scene_number": 1,
      "location": "Known location",
      "time_of_day": "Specific time",
      "visual_description": "Filmable visual action and composition",
      "characters_present": ["Exact character names from canon"],
      "action": "What visibly happens",
      "dialogue": [
        {"character": "Exact character name", "line": "Spoken dialogue", "delivery": "Performance direction"}
      ],
      "sound": "Diegetic sound or music cue; no external narrator",
      "transition": "Transition to next scene"
    }
  ],
  "cliffhanger": "Strong final beat that motivates the next episode",
  "continuity_out": {
    "character_states": ["Updated emotional/physical facts"],
    "unresolved_threads": ["Questions and conflicts still open"],
    "new_facts": ["Facts future episodes must preserve"],
    "forbidden_contradictions": ["Facts that must not be contradicted"]
  }
}

Requirements:
- Include at least 4 substantial scenes and at least 12 dialogue lines total.
- Dialogue must be spoken by characters; do not use an external narrator.
- Use only established characters and locations unless the master story
  explicitly introduces a new one.
- Preserve names, appearances, motivations, relationships and world rules.
- Give each scene a clear visual action that can later be produced.
- The cliffhanger must follow naturally from the episode, not be random.
- No camera-only filler, placeholder dialogue or repeated exposition.
- For children's content, keep dialogue and danger age-appropriate.
- Do not claim that media was generated, approved or published.
"""


def _parse_json(raw):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("The AI returned an empty script response.")
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, count=1, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned, count=1)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ValueError("Episode script response is not valid JSON.") from exc
    if not isinstance(value, dict):
        raise ValueError("Episode script must be a JSON object.")
    return value


def validate_episode_script(data, expected_title=None, allowed_characters=None, allowed_locations=None):
    if not isinstance(data, dict):
        raise ValueError("Episode script must be an object.")
    for field in ("title", "logline", "opening_hook", "cliffhanger"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ValueError(f"Episode script requires {field}.")
    if expected_title and data["title"].strip() != expected_title.strip():
        raise ValueError("Generated script title must match the registered episode title.")
    scenes = data.get("scenes")
    if not isinstance(scenes, list) or len(scenes) < 4:
        raise ValueError("Episode script must contain at least four scenes.")
    dialogue_count = 0
    validated_scenes = []
    for expected_number, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict) or scene.get("scene_number") != expected_number:
            raise ValueError("Scene numbers must be consecutive, starting at 1.")
        for field in ("location", "time_of_day", "visual_description", "action"):
            if not isinstance(scene.get(field), str) or not scene[field].strip():
                raise ValueError(f"Scene {expected_number} requires {field}.")
        characters = scene.get("characters_present")
        dialogue = scene.get("dialogue")
        if not isinstance(characters, list) or not all(isinstance(x, str) for x in characters):
            raise ValueError(f"Scene {expected_number} characters_present must be a list.")
        if allowed_characters is not None and any(
            character not in allowed_characters for character in characters
        ):
            raise ValueError(f"Scene {expected_number} uses a character outside the master-story canon.")
        if allowed_locations is not None and scene["location"] not in allowed_locations:
            raise ValueError(f"Scene {expected_number} uses a location outside the master-story canon.")
        if not isinstance(dialogue, list):
            raise ValueError(f"Scene {expected_number} dialogue must be a list.")
        for line in dialogue:
            if not isinstance(line, dict) or not str(line.get("character", "")).strip() or not str(line.get("line", "")).strip():
                raise ValueError(f"Scene {expected_number} contains invalid dialogue.")
            if line["character"] not in characters:
                raise ValueError(f"Dialogue speaker {line['character']} is not in the scene.")
            dialogue_count += 1
        validated_scenes.append(scene)
    if dialogue_count < 12:
        raise ValueError("Episode script must contain at least twelve dialogue lines.")
    continuity = data.get("continuity_out")
    if not isinstance(continuity, dict):
        raise ValueError("Episode script requires continuity_out.")
    for field in ("character_states", "unresolved_threads", "new_facts", "forbidden_contradictions"):
        if not isinstance(continuity.get(field), list):
            raise ValueError(f"Continuity output requires {field} list.")
    return {**data, "scenes": validated_scenes, "dialogue_line_count": dialogue_count}


def render_episode_script(story_title, episode, data):
    data = validate_episode_script(data, episode["title"])
    lines = [
        f"# {story_title} — Episode {episode['episode_number']}: {data['title']}", "",
        f"**Logline:** {data['logline']}", "",
        "## Opening Hook", "", data["opening_hook"], "",
    ]
    for scene in data["scenes"]:
        lines.extend([
            f"## Scene {scene['scene_number']} — {scene['location']}",
            f"**Time:** {scene['time_of_day']}", "",
            f"**Visual:** {scene['visual_description']}", "",
            f"**Action:** {scene['action']}", "",
        ])
        for line in scene["dialogue"]:
            lines.append(f"**{line['character']}** ({line.get('delivery', 'Natural')}): {line['line']}")
        lines.extend([f"**Sound:** {scene.get('sound', 'Natural scene sound')}",
                      f"**Transition:** {scene.get('transition', 'Cut')}", ""])
    lines.extend(["## Cliffhanger", "", data["cliffhanger"], "", "## Continuity Out", ""])
    for field, label in (
        ("character_states", "Character states"),
        ("unresolved_threads", "Unresolved threads"),
        ("new_facts", "New facts"),
        ("forbidden_contradictions", "Do not contradict"),
    ):
        lines.append(f"### {label}")
        lines.extend(f"- {item}" for item in data["continuity_out"][field])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _read_master_story(story):
    path = Path(story["master_story_path"])
    if not path.is_file():
        raise ValueError("A saved master story is required before episode scripting.")
    return path.read_text(encoding="utf-8")


def _canon_names(master_text, section_heading):
    """Extract third-level canon headings under a named second-level section."""
    sections = re.split(r"(?m)^## ", master_text)
    for section in sections:
        if section.splitlines() and section.splitlines()[0].strip() == section_heading:
            return {
                match.group(1).strip()
                for match in re.finditer(r"(?m)^### (.+?)\s*$", section)
            }
    return set()


def generate_episode_script(
    db_path, story_id, episode_number, output_root="artifacts/scripts",
    project_root=None,
):
    """Generate one episode at a time and persist script plus continuity.

    project_root lets background workers resolve stored relative master-story
    paths independently of the process's current working directory.
    """
    story = get_story(db_path, story_id)
    if story and project_root and story.get("master_story_path"):
        master_path = Path(story["master_story_path"])
        if not master_path.is_absolute():
            story = dict(story)
            story["master_story_path"] = str(Path(project_root) / master_path)
    if not story:
        raise ValueError("Story does not exist.")
    episodes = [
        item for item in list_episodes(db_path, story_id)
        if item["episode_number"] == episode_number
    ]
    if not episodes:
        raise ValueError("Episode is not registered in this story.")
    episode = episodes[0]
    if episode["status"] not in {"planned", "script_pending", "failed"}:
        raise ValueError("Episode is not in a script-writable state.")
    if not isinstance(episode_number, int) or isinstance(episode_number, bool) or episode_number < 1:
        raise ValueError("Episode number must be a positive integer.")
    master = _read_master_story(story)
    allowed_characters = _canon_names(master, "Character Canon")
    allowed_locations = _canon_names(master, "Locations")
    if not allowed_characters or not allowed_locations:
        raise ValueError("Master story is missing structured character or location canon headings.")
    previous = get_continuity(db_path, story_id, episode_number - 1) if episode_number > 1 else []
    previous_record = previous[0]["continuity"] if previous else {}
    response = generate_text_verified(
        EPISODE_SCRIPT_INSTRUCTIONS
        + "\n\nMASTER STORY CANON:\n" + master
        + "\n\nREGISTERED EPISODE:\n" + json.dumps({
            "number": episode_number, "title": episode["title"],
            "summary": episode["summary"],
        }, ensure_ascii=False)
        + "\n\nPREVIOUS CONTINUITY:\n" + json.dumps(previous_record, ensure_ascii=False)
        + "\n\nWrite this complete episode now.",
        system_instruction=(
            "You are the episode screenwriter for TRIPPIE AI STUDIO. "
            "Write a complete, production-ready episode and return only the requested JSON."
        ),
    )
    if response.get("finish_reason") != "STOP":
        raise RuntimeError("Episode script generation was not completed.")
    data = validate_episode_script(
        _parse_json(response.get("text", "")),
        episode["title"],
        allowed_characters=allowed_characters,
        allowed_locations=allowed_locations,
    )
    root = Path(output_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = (root / f"story_{story_id:04d}_episode_{episode_number:03d}.md").resolve()
    if root not in target.parents:
        raise ValueError("Unsafe episode-script output path.")
    target.write_text(render_episode_script(story["title"], episode, data), encoding="utf-8")
    save_episode_script(
        db_path, episode["id"], str(target),
        summary=data["logline"],
    )
    save_continuity(db_path, story_id, episode_number, data["continuity_out"])
    return {
        "story_id": story_id,
        "episode_id": episode["id"],
        "episode_number": episode_number,
        "script_path": str(target),
        "scene_count": len(data["scenes"]),
        "dialogue_line_count": data["dialogue_line_count"],
        "generation": {
            "model": response.get("model"),
            "finish_reason": response.get("finish_reason"),
            "usage": response.get("usage", {}),
        },
        "human_review_required": True,
    }
