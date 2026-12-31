"""Owner-controlled autonomous episode scripting and production scheduling.

Autonomy is opt-in through TRIPPIE_AUTONOMOUS_PRODUCTION=1. The scheduler
continues an owner-created series only after its master story is reviewed.
It never auto-approves an existing/manual script, activates agents, or
connects providers.
"""

import os
from pathlib import Path

from .audio_providers import UnconfiguredAudioProvider, get_audio_provider
from .episode_writer import generate_episode_script
from .production_pipeline import get_episode_pipeline, init_pipeline_schema, start_episode_generation
from .series_manager import (
    get_story,
    list_episodes,
    list_stories,
    approve_episode_autonomously,
)
from .video_providers import UnconfiguredVideoProvider, get_video_provider


APPROVED_PREVIOUS_STATES = {
    "qc_approved",
    "marketing_pending",
    "distribution_pending",
    "published",
}


def _enabled(environ):
    value = str(environ.get("TRIPPIE_AUTONOMOUS_PRODUCTION", "")).strip().lower()
    return value in {"1", "true", "yes", "on"}


def _provider_ready(video_provider_name, audio_provider_name):
    if not video_provider_name or not audio_provider_name:
        return False, "Both TRIPPIE_VIDEO_PROVIDER and TRIPPIE_AUDIO_PROVIDER must be selected."
    try:
        video = get_video_provider(video_provider_name)
        audio = get_audio_provider(audio_provider_name)
    except Exception as exc:
        return False, f"Selected production provider could not be loaded: {exc}"
    if isinstance(video, UnconfiguredVideoProvider):
        return False, "The selected video provider is unconfigured."
    if isinstance(audio, UnconfiguredAudioProvider):
        return False, "The selected audio provider is unconfigured."
    return True, ""


def _prompt_for_episode(story, episode):
    return (
        f"Create the next production-ready episode of {story['title']!r}. "
        f"Category: {story['category']}. Format: {story['format']}. "
        f"Follow the human-reviewed master story, the exact approved episode "
        f"script, character canon, and previous continuity. Preserve the episode "
        f"title {episode['title']!r}, its registered summary, scene order, direct "
        "character dialogue, and cliffhanger. Produce visual performances only; "
        "the selected audio provider supplies the spoken dialogue separately."
    )


def run_once(
    db_path="data/studio.db",
    thinker_agent_id=2,
    video_provider_name=None,
    audio_provider_name=None,
    environ=None,
):
    """Generate/queue at most one next episode, or resume one QC correction."""
    env = os.environ if environ is None else environ
    if not _enabled(env):
        return {
            "status": "disabled",
            "message": "Autonomous production is off. Set TRIPPIE_AUTONOMOUS_PRODUCTION=1 to opt in.",
        }

    video_name = str(
        env.get("TRIPPIE_VIDEO_PROVIDER", "")
        if video_provider_name is None else video_provider_name
    ).strip()
    audio_name = str(
        env.get("TRIPPIE_AUDIO_PROVIDER", "")
        if audio_provider_name is None else audio_provider_name
    ).strip()
    ready, reason = _provider_ready(video_name, audio_name)
    if not ready:
        return {"status": "blocked", "message": reason}

    from .db import connect

    with connect(db_path) as db:
        thinker = db.execute(
            "SELECT id, name, role, status FROM agents WHERE id=?",
            (thinker_agent_id,),
        ).fetchone()
        producer = db.execute(
            "SELECT id, name, status FROM agents WHERE lower(name)='video producer' ORDER BY id LIMIT 1"
        ).fetchone()

    if not thinker or thinker["status"] != "active" or "creative" not in thinker["role"].lower():
        return {"status": "paused", "message": "The active Thinker Agent is required."}
    if not producer or producer["status"] != "active":
        return {"status": "paused", "message": "The Video Producer must be active."}

    init_pipeline_schema(db_path)

    # Do not queue another episode while any episode is generating or waiting
    # for QC. This deliberately keeps the global production queue conservative.
    with connect(db_path) as db:
        active = db.execute(
            """
            SELECT episode_id, state FROM episode_pipeline
            WHERE state IN ('generating', 'qc_pending')
            ORDER BY updated_at, episode_id LIMIT 1
            """
        ).fetchone()
    if active:
        return {
            "status": "busy",
            "episode_id": active["episode_id"],
            "pipeline_state": active["state"],
            "message": "An episode is already generating or waiting for QC.",
        }

    # Corrections always take priority over new episodes. The approved script
    # and canon are preserved; start_episode_generation appends QC instructions.
    with connect(db_path) as db:
        correction = db.execute(
            """
            SELECT p.episode_id, e.title, e.story_id, s.title AS story_title,
                   s.category, s.format
            FROM episode_pipeline p
            JOIN episodes e ON e.id=p.episode_id
            JOIN stories s ON s.id=e.story_id
            WHERE p.state='revision_requested'
              AND s.master_story_reviewed=1
            ORDER BY p.updated_at, p.episode_id LIMIT 1
            """
        ).fetchone()
    if correction:
        story = get_story(db_path, correction["story_id"])
        episode = next(
            item for item in list_episodes(db_path, correction["story_id"])
            if item["id"] == correction["episode_id"]
        )
        pipeline = start_episode_generation(
            db_path,
            episode["id"],
            _prompt_for_episode(story, episode),
        )
        return {
            "status": "correction_queued",
            "story_id": story["id"],
            "episode_id": episode["id"],
            "generation_count": pipeline["generation_count"],
        }

    project_root = Path(db_path).expanduser().resolve().parent.parent
    for story_summary in list_stories(db_path):
        story = get_story(db_path, story_summary["id"])
        if not story or not story.get("master_story_reviewed") or not story.get("master_story_path"):
            continue

        episodes = list_episodes(db_path, story["id"])
        for index, episode in enumerate(episodes):
            pipeline = get_episode_pipeline(db_path, episode["id"])
            state = pipeline["state"] if pipeline else None

            if state in APPROVED_PREVIOUS_STATES:
                continue
            if state in {"generating", "qc_pending"}:
                break
            if state == "blocked":
                # Owner intervention is required for this series; do not skip
                # its failed episode and silently create later episodes.
                break

            earlier = episodes[:index]
            earlier_passed = True
            for previous in earlier:
                previous_pipeline = get_episode_pipeline(db_path, previous["id"])
                previous_state = previous_pipeline["state"] if previous_pipeline else None
                if previous_state not in APPROVED_PREVIOUS_STATES:
                    earlier_passed = False
                    break
            if not earlier_passed:
                break

            script_generated = False
            if not episode.get("script_path"):
                if episode["status"] not in {"planned", "script_pending", "failed"}:
                    break
                generated = generate_episode_script(
                    db_path,
                    story["id"],
                    episode["episode_number"],
                    output_root=str(project_root / "artifacts" / "scripts"),
                    project_root=str(project_root),
                )
                if not generated.get("script_path") or not Path(generated["script_path"]).is_file():
                    raise RuntimeError("Episode writer did not produce a verifiable script file.")
                # Record a distinct autonomous approval. Never set the
                # human_reviewed flag for work that a person did not review.
                approve_episode_autonomously(
                    db_path,
                    episode["id"],
                    "Opt-in autonomous mode; episode writer structural validation passed.",
                )
                script_generated = True
                episode = next(
                    item for item in list_episodes(db_path, story["id"])
                    if item["id"] == episode["id"]
                )
            elif not episode.get("human_reviewed") and not episode.get("autonomous_approved"):
                return {
                    "status": "waiting_for_review",
                    "story_id": story["id"],
                    "episode_id": episode["id"],
                    "message": "An existing script is not marked reviewed; autonomous mode will not approve manual edits.",
                }

            queued = start_episode_generation(
                db_path,
                episode["id"],
                _prompt_for_episode(story, episode),
            )
            return {
                "status": "queued",
                "story_id": story["id"],
                "episode_id": episode["id"],
                "episode_number": episode["episode_number"],
                "script_generated": script_generated,
                "generation_count": queued["generation_count"],
            }

    return {
        "status": "idle",
        "message": "No reviewed series has a next episode ready for autonomous production.",
    }
