"""Video Producer worker: video + character dialogue -> final MP4 -> technical QC.

Both video and audio adapters must be explicitly registered and selected.
The worker never treats a prompt, task ID, or provider response as proof that
media was generated.
"""
import argparse
import json
import os
import re
from pathlib import Path

from .audio_assembler import AudioAssemblyError, assemble_dialogue_audio, dialogue_start_times
from .audio_providers import (
    AudioProviderNotConfigured,
    AudioGenerationRequest,
    UnconfiguredAudioProvider,
    get_audio_provider,
    validate_audio_result,
)
from .cinematic_assembler import assemble_episode
from .production_finisher import finish_episode_video
from .db import connect
from .production_pipeline import submit_video_for_qc
from .video_providers import (
    ProviderNotConfigured,
    VideoGenerationRequest,
    UnconfiguredVideoProvider,
    get_video_provider,
    validate_generation_result,
)


def _project_root(db_path):
    return Path(db_path).resolve().parent.parent


def _read_approved_script(project_root, script_path):
    supplied = Path(script_path)
    candidate = supplied if supplied.is_absolute() else project_root / supplied
    allowed_root = (project_root / "artifacts" / "scripts").resolve()
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(allowed_root)
    except (OSError, ValueError) as exc:
        raise ValueError("Episode script must exist inside artifacts/scripts.") from exc
    if not resolved.is_file() or resolved.stat().st_size <= 0:
        raise ValueError("Episode script is missing or empty.")
    return resolved.read_text(encoding="utf-8")


def parse_episode_scenes(script_text):
    """Extract structured scene direction and dialogue from reviewed Markdown."""
    if not isinstance(script_text, str) or not script_text.strip():
        raise ValueError("A non-empty reviewed script is required.")
    matches = list(re.finditer(r"(?m)^## Scene (\d+) — (.+?)\s*$", script_text))
    if len(matches) < 4:
        raise ValueError("The reviewed script must contain at least four numbered scenes.")
    scenes = []
    for index, match in enumerate(matches):
        number = int(match.group(1))
        if number != index + 1:
            raise ValueError("Scene numbers must be consecutive and start at 1.")
        end = matches[index + 1].start() if index + 1 < len(matches) else len(script_text)
        block = script_text[match.end():end]
        def field(label):
            found = re.search(rf"(?m)^\*\*{re.escape(label)}:\*\*\s*(.+?)\s*$", block)
            return found.group(1).strip() if found else ""
        dialogue = []
        for line in block.splitlines():
            spoken = re.match(r"^\*\*(.+?)\*\* \((.*?)\):\s*(.+)$", line.strip())
            if spoken:
                dialogue.append({
                    "character": spoken.group(1).strip(),
                    "delivery": spoken.group(2).strip(),
                    "line": spoken.group(3).strip(),
                })
        scene = {
            "scene_number": number,
            "location": match.group(2).strip(),
            "time_of_day": field("Time"),
            "visual_description": field("Visual"),
            "action": field("Action"),
            "dialogue": dialogue,
            "sound": field("Sound"),
            "transition": field("Transition"),
        }
        for required in ("location", "time_of_day", "visual_description", "action"):
            if not scene[required]:
                raise ValueError(f"Scene {number} is missing {required}.")
        if not dialogue:
            raise ValueError(f"Scene {number} has no direct character dialogue.")
        scenes.append(scene)
    return tuple(scenes)


def _read_approved_master(project_root, master_path):
    supplied = Path(master_path)
    candidate = supplied if supplied.is_absolute() else project_root / supplied
    allowed_root = (project_root / "artifacts" / "stories").resolve()
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(allowed_root)
    except (OSError, ValueError) as exc:
        raise ValueError("Reviewed master story must exist inside artifacts/stories.") from exc
    if not resolved.is_file() or resolved.stat().st_size <= 0:
        raise ValueError("Reviewed master story is missing or empty.")
    return resolved.read_text(encoding="utf-8")


def parse_character_voice_profiles(master_story_text):
    """Read stable appearance/personality/voice guidance from the reviewed canon."""
    if not isinstance(master_story_text, str) or not master_story_text.strip():
        raise ValueError("Reviewed master-story canon is required.")
    section = re.search(
        r"(?ms)^## Character Canon\s*(.*?)(?=^## |\Z)",
        master_story_text,
    )
    if not section:
        raise ValueError("Master story is missing its Character Canon section.")
    headings = list(re.finditer(r"(?m)^### (.+?)\s*$", section.group(1)))
    profiles = {}
    content = section.group(1)
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(content)
        block = content[heading.end():end]
        name = heading.group(1).strip()
        def detail(label):
            match = re.search(
                rf"(?m)^- \*\*{re.escape(label)}:\*\*\s*(.+?)\s*$",
                block,
            )
            return match.group(1).strip() if match else ""
        profile = {
            "appearance": detail("Appearance"),
            "personality": detail("Personality"),
            "voice_profile": detail("Voice profile"),
            "story_role": detail("Role"),
        }
        if not profile["appearance"] or not profile["voice_profile"]:
            raise ValueError(f"Character canon is missing appearance or voice profile for {name}.")
        profiles[name] = profile
    if not profiles:
        raise ValueError("Character Canon contains no character profiles.")
    return profiles


def build_audio_generation_request(
    episode_id, scenes, master_story_text, output_dir,
    language="en", music_prompt=None,
):
    """Create ordered dialogue-to-speech input with canon-bound voice profiles."""
    profiles = parse_character_voice_profiles(master_story_text)
    dialogue = []
    for scene in scenes:
        for line in scene.get("dialogue", []):
            character = line.get("character")
            if character not in profiles:
                raise ValueError(
                    f"Dialogue speaker '{character}' is missing from Character Canon."
                )
            dialogue.append({
                "scene_number": scene["scene_number"],
                "location": scene["location"],
                "character": character,
                "delivery": line.get("delivery", "Natural"),
                "text": line["line"],
            })
    if not dialogue:
        raise ValueError("The episode contains no character dialogue to synthesize.")
    return AudioGenerationRequest(
        episode_id=episode_id,
        dialogue_lines=tuple(dialogue),
        voice_profiles=profiles,
        output_dir=Path(output_dir),
        language=language,
        music_prompt=music_prompt,
        metadata={"scene_count": len(scenes), "dialogue_line_count": len(dialogue)},
    )


def build_generation_prompt(base_prompt, script_text, episode):
    """Ask the video adapter for visuals; dialogue is synthesized separately."""
    if not isinstance(script_text, str) or not script_text.strip():
        raise ValueError("A non-empty approved episode script is required.")
    if not isinstance(base_prompt, str) or not base_prompt.strip():
        raise ValueError("A generation prompt is required.")
    return (
        f"{base_prompt.strip()}\n\n"
        "PRODUCTION RULES:\n"
        "- Follow the approved script in scene order.\n"
        "- Preserve established character appearance, clothing and locations.\n"
        "- Render expressive, believable character performances and mouth movements.\n"
        "- The finished episode must contain direct in-scene character dialogue spoken "
        "by the on-screen characters. The studio will synthesize the approved lines "
        "separately and mix them into the episode; do not generate duplicate speech, "
        "lyrics or an external narrator.\n"
        "- Preserve the written cliffhanger and continuity.\n"
        "- Do not invent a different ending or omit scenes.\n\n"
        f"APPROVED EPISODE SCRIPT:\n{script_text.strip()}\n"
    )


def _validate_scene_timeline(timeline, expected_scene_count):
    """Require one ordered timing record for every reviewed script scene."""
    if not isinstance(timeline, list) or len(timeline) != expected_scene_count:
        raise ValueError("Provider scene_timeline must contain one entry per reviewed scene.")
    numbers = [item.get("scene_number") if isinstance(item, dict) else None for item in timeline]
    if numbers != list(range(1, expected_scene_count + 1)):
        raise ValueError("Provider scene_timeline scene numbers must be consecutive and ordered.")
    # Reuse the dialogue timing validator with a harmless in-scene marker to
    # validate each record's start and duration before using provider metadata.
    try:
        dialogue_start_times(
            timeline,
            [{"scene_number": number, "offset_seconds": 0.0} for number in numbers],
        )
    except AudioAssemblyError as exc:
        raise ValueError(f"Provider scene_timeline is invalid: {exc}") from exc
    return timeline


def _record_generation_error(db_path, episode_id, message):
    with connect(db_path) as db:
        db.execute(
            """UPDATE episode_pipeline SET last_error=?,
               updated_at=CURRENT_TIMESTAMP WHERE episode_id=? AND state='generating'""",
            (str(message)[:2000], episode_id),
        )
        db.execute(
            """INSERT INTO episode_events(story_id, episode_id, event, details)
               SELECT story_id, id, 'generation_failed', ?
               FROM episodes WHERE id=?""",
            (str(message)[:2000], episode_id),
        )
        db.commit()


def _select_audio_provider(audio_provider=None, provider_name=None):
    """Resolve audio adapter before invoking video generation."""
    if audio_provider is not None:
        selected = audio_provider
    else:
        selected = get_audio_provider(
            provider_name or os.environ.get("TRIPPIE_AUDIO_PROVIDER", "")
        )
    if isinstance(selected, UnconfiguredAudioProvider):
        raise AudioProviderNotConfigured(
            "No dialogue audio provider is configured. Select TRIPPIE_AUDIO_PROVIDER "
            "before generating video so the episode cannot be left without dialogue."
        )
    if not callable(getattr(selected, "generate_audio", None)):
        raise TypeError("Selected audio provider must implement generate_audio(request).")
    return selected


def run_once(
    db_path="data/studio.db", agent_id=None, provider_name=None, provider=None,
    audio_provider=None, audio_provider_name=None,
):
    """Generate video and canon-bound dialogue, mix the final MP4, then submit to QC."""
    try:
        selected_provider = provider or get_video_provider(provider_name)
    except ProviderNotConfigured as exc:
        return {"status": "blocked", "message": str(exc)}
    if isinstance(selected_provider, UnconfiguredVideoProvider):
        return {
            "status": "blocked",
            "message": "No video-generation provider is configured. Register and select a provider adapter first.",
        }

    try:
        selected_audio_provider = _select_audio_provider(
            audio_provider, audio_provider_name
        )
    except AudioProviderNotConfigured as exc:
        return {"status": "blocked", "message": str(exc)}

    with connect(db_path) as db:
        if agent_id is None:
            agent = db.execute(
                "SELECT id, name, status FROM agents WHERE name='Video Producer' ORDER BY id LIMIT 1"
            ).fetchone()
        else:
            agent = db.execute(
                "SELECT id, name, status FROM agents WHERE id=?",
                (agent_id,),
            ).fetchone()
        if not agent:
            raise ValueError("Video Producer agent does not exist.")
        if agent["status"] != "active":
            return {"status": "paused", "message": "Video Producer agent is not active."}
        row = db.execute(
            """
            SELECT p.episode_id, p.generation_prompt, p.generation_count,
                   e.script_path, e.episode_number, e.title AS episode_title,
                   e.story_id, s.title AS story_title, s.category,
                   s.master_story_path, s.planned_episode_count
            FROM episode_pipeline p
            JOIN episodes e ON e.id=p.episode_id
            JOIN stories s ON s.id=e.story_id
            WHERE p.state='generating'
            ORDER BY p.updated_at, p.episode_id
            LIMIT 1
            """
        ).fetchone()
    if not row:
        return {"status": "idle", "message": "No episodes are queued for video generation."}

    episode_id = row["episode_id"]
    project_root = _project_root(db_path)
    media_root = project_root / "media"
    try:
        script_text = _read_approved_script(project_root, row["script_path"])
        scenes = parse_episode_scenes(script_text)
        master_canon = _read_approved_master(project_root, row["master_story_path"])
        character_profiles = parse_character_voice_profiles(master_canon)
        prompt = build_generation_prompt(row["generation_prompt"], script_text, dict(row))
        output_dir = (
            media_root / "incoming" / "provider_jobs"
            / f"episode_{episode_id}" / f"generation_{row['generation_count']}"
        )
        output_dir.mkdir(parents=True, exist_ok=True)
        request = VideoGenerationRequest(
            episode_id=episode_id,
            prompt=prompt,
            output_dir=output_dir,
            scenes=scenes,
            aspect_ratio="9:16",
            metadata={
                "story_id": row["story_id"],
                "story_title": row["story_title"],
                "episode_number": row["episode_number"],
                "episode_title": row["episode_title"],
                "category": row["category"],
                "master_story_canon": master_canon,
                "character_profiles": character_profiles,
                "scene_count": len(scenes),
                "spoken_dialogue_generated_separately": True,
            },
        )
        result = selected_provider.generate(request)
        verified_files = validate_generation_result(result, output_dir)
        output_mode = result.metadata.get("output_mode")
        if output_mode not in {None, "episode", "scene_clips"}:
            raise ValueError("Provider output_mode must be 'episode' or 'scene_clips'.")
        if output_mode == "episode" and len(verified_files) != 1:
            raise ValueError("A complete-episode provider must return exactly one file.")
        if output_mode == "scene_clips" and len(verified_files) != len(scenes):
            raise ValueError("Scene-clip provider must return exactly one file per script scene.")
        if output_mode is None and len(verified_files) > 1 and len(verified_files) != len(scenes):
            raise ValueError("Multiple provider clips must match the reviewed script scene count.")

        scene_manifest_items = []
        for index, path in enumerate(verified_files, start=1):
            label = (
                "Complete episode" if len(verified_files) == 1
                else f"Scene {scenes[index - 1]['scene_number']} — {scenes[index - 1]['location']}"
            )
            scene_manifest_items.append({
                "video": path.relative_to(media_root.resolve()).as_posix(),
                "label": label,
            })
        manifest = {
            "version": 1,
            "title": row["episode_title"],
            "aspect_ratio": request.aspect_ratio,
            "theme": "cinematic_drama",
            "scenes": scene_manifest_items,
            "output_name": f"episode_{episode_id}_generation_{row['generation_count']}.mp4",
        }
        manifest_dir = project_root / "artifacts" / "scene_manifests"
        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = manifest_dir / (
            f"episode_{episode_id}_generation_{row['generation_count']}.json"
        )
        temporary = manifest_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(manifest_path)

        assembled = assemble_episode(manifest, media_root)
        scene_timeline = assembled["scene_timeline"]
        if len(verified_files) == 1 and len(scenes) > 1:
            # A single full-episode file needs provider-supplied scene timing;
            # assuming equal scene lengths would desynchronize dialogue.
            provider_metadata = result.metadata if isinstance(result.metadata, dict) else {}
            scene_timeline = _validate_scene_timeline(
                provider_metadata.get("scene_timeline"), len(scenes)
            )
        audio_output_dir = output_dir / "audio"
        audio_output_dir.mkdir(parents=True, exist_ok=True)
        audio_request = build_audio_generation_request(
            episode_id, scenes, master_canon, audio_output_dir
        )
        audio_result = selected_audio_provider.generate_audio(audio_request)
        validate_audio_result(
            audio_result, audio_output_dir, len(audio_request.dialogue_lines)
        )
        # Validate timing before invoking FFmpeg, so bad offsets cannot produce
        # an apparently successful but incorrectly synchronized episode.
        dialogue_start_times(scene_timeline, audio_result.dialogue_timing)
        mixed = assemble_dialogue_audio(
            assembled["media_path"],
            audio_result,
            scene_timeline,
            media_root,
            (
                Path("incoming") / "assembled"
                / f"episode_{episode_id}_generation_{row['generation_count']}_with_dialogue.mp4"
            ).as_posix(),
            original_audio_volume=0.18,
        )
        finished = finish_episode_video(
            video_path=mixed["media_path"],
            audio_result=audio_result,
            dialogue_lines=audio_request.dialogue_lines,
            scene_timeline=scene_timeline,
            episode_metadata={
                "episode_id": episode_id,
                "generation_count": row["generation_count"],
                "series_title": row["story_title"],
                "episode_title": row["episode_title"],
                "episode_number": row["episode_number"],
                "planned_episode_count": row["planned_episode_count"],
            },
            media_root=media_root,
            output_path=(
                Path("incoming") / "assembled"
                / f"episode_{episode_id}_generation_{row['generation_count']}_finished.mp4"
            ).as_posix(),
            project_root=project_root,
        )
        pipeline = submit_video_for_qc(
            db_path,
            episode_id,
            finished["media_path"],
            media_root,
        )
        return {
            "status": "submitted_for_qc",
            "episode_id": episode_id,
            "video_provider": result.provider,
            "audio_provider": audio_result.provider,
            "dialogue_line_count": len(audio_request.dialogue_lines),
            "scene_count": len(scenes),
            "scene_manifest": str(manifest_path),
            "media_path": finished["media_path"],
            "assembly": assembled,
            "audio_mix": mixed,
            "finishing": finished,
            "pipeline": pipeline,
        }
    except Exception as exc:
        _record_generation_error(db_path, episode_id, f"{type(exc).__name__}: {exc}")
        raise


def main():
    parser = argparse.ArgumentParser(description="Generate one queued TRIPPIE AI STUDIO episode.")
    parser.add_argument("--database", default="data/studio.db")
    parser.add_argument("--provider", default=None, help="Registered video provider identifier.")
    parser.add_argument("--audio-provider", default=None, help="Registered audio provider identifier.")
    parser.add_argument("--agent-id", type=int, default=None)
    args = parser.parse_args()
    try:
        print(run_once(
            args.database, args.agent_id, args.provider,
            audio_provider_name=args.audio_provider,
        ))
    except Exception as exc:
        parser.exit(1, f"Generation worker failed: {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
