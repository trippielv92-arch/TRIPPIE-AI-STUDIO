"""Video Producer worker: provider output -> cinematic assembly -> technical QC.

A provider adapter must be explicitly registered and selected. The default
installation is deliberately unconfigured and makes no external requests.
"""
import argparse
import json
from pathlib import Path

from .cinematic_assembler import assemble_episode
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


def build_generation_prompt(base_prompt, script_text, episode):
    """Combine the approved script and correction instructions for a provider."""
    if not isinstance(script_text, str) or not script_text.strip():
        raise ValueError("A non-empty approved episode script is required.")
    if not isinstance(base_prompt, str) or not base_prompt.strip():
        raise ValueError("A generation prompt is required.")
    return (
        f"{base_prompt.strip()}\n\n"
        "PRODUCTION RULES:\n"
        "- Follow the approved script in scene order.\n"
        "- Preserve established character appearance, clothing, voices and locations.\n"
        "- Use direct in-scene character dialogue; do not add an external narrator.\n"
        "- Preserve the written cliffhanger and continuity.\n"
        "- Do not invent a different ending or omit scenes.\n\n"
        f"APPROVED EPISODE SCRIPT:\n{script_text.strip()}\n"
    )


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


def run_once(db_path="data/studio.db", agent_id=None, provider_name=None, provider=None):
    """Generate and submit one queued episode to technical verification/QC."""
    try:
        selected_provider = provider or get_video_provider(provider_name)
    except ProviderNotConfigured as exc:
        return {"status": "blocked", "message": str(exc)}
    if isinstance(selected_provider, UnconfiguredVideoProvider):
        return {
            "status": "blocked",
            "message": "No video-generation provider is configured. Register and select a provider adapter first.",
        }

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
                   e.story_id, s.title AS story_title, s.category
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
            aspect_ratio="9:16",
            metadata={
                "story_id": row["story_id"],
                "story_title": row["story_title"],
                "episode_number": row["episode_number"],
                "episode_title": row["episode_title"],
                "category": row["category"],
            },
        )
        result = selected_provider.generate(request)
        verified_files = validate_generation_result(result, output_dir)
        scenes = [
            {
                "video": path.relative_to(media_root.resolve()).as_posix(),
                "label": f"Scene {index}",
            }
            for index, path in enumerate(verified_files, start=1)
        ]
        manifest = {
            "version": 1,
            "title": row["episode_title"],
            "aspect_ratio": request.aspect_ratio,
            "scenes": scenes,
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
        pipeline = submit_video_for_qc(
            db_path,
            episode_id,
            assembled["media_path"],
            media_root,
        )
        return {
            "status": "submitted_for_qc",
            "episode_id": episode_id,
            "provider": result.provider,
            "scene_count": len(verified_files),
            "scene_manifest": str(manifest_path),
            "media_path": assembled["media_path"],
            "assembly": assembled,
            "pipeline": pipeline,
        }
    except Exception as exc:
        _record_generation_error(db_path, episode_id, f"{type(exc).__name__}: {exc}")
        raise


def main():
    parser = argparse.ArgumentParser(description="Generate one queued TRIPPIE AI STUDIO episode.")
    parser.add_argument("--database", default="data/studio.db")
    parser.add_argument("--provider", default=None, help="Registered provider identifier.")
    parser.add_argument("--agent-id", type=int, default=None)
    args = parser.parse_args()
    try:
        print(run_once(args.database, args.agent_id, args.provider))
    except Exception as exc:
        parser.exit(1, f"Generation worker failed: {type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
