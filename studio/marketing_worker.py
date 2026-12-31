"""Marketing automation worker for QC-approved episodes."""

import json
import re
from pathlib import Path

from .ai_service import generate_text
from .db import connect, log_event
from .production_pipeline import get_episode_pipeline, save_marketing_package
from .thumbnail_renderer import render_episode_thumbnails

MARKETING_SYSTEM = """
You are the Marketing Agent for TRIPPIE AI STUDIO, an original entertainment
studio publishing realistic drama, cartoons, talking animals, fantasy, comedy,
educational entertainment and mixed-character stories.

Create platform-specific metadata for the supplied QC-approved episode.
Only describe events, characters, themes and promises supported by the script.
Do not invent actors, awards, facts, endorsements, release dates or plot events.
Avoid misleading clickbait, spam hashtags, unrelated trending tags and keyword
stuffing. Respect the intended audience and flag age suitability conservatively.

Return ONLY JSON with this schema:
{
 "campaign_angle": "one sentence",
 "audience": "intended audience",
 "content_rating": "general|parental_guidance|teen|adult_review_required",
 "spoiler_policy": "how captions avoid revealing key twists",
 "hook": "short opening hook",
 "thumbnail_brief": "visual thumbnail concept; do not claim an image was made",
 "alt_text": "accessible thumbnail description",
 "short_teaser": "short promotional teaser",
 "platforms": {
   "youtube": {"title":"...", "description":"...", "tags":["..."], "hashtags":["..."]},
   "tiktok": {"caption":"...", "hashtags":["..."]},
   "instagram": {"caption":"...", "hashtags":["..."]},
   "facebook": {"caption":"...", "hashtags":["..."]}
 },
 "disclosure_notes": ["disclosures or rights checks still needed"],
 "posting_notes": ["platform-specific cautions"]
}
Keep copy natural, accurate, platform-appropriate and non-repetitive.
"""

PLATFORMS = ("youtube", "tiktok", "instagram", "facebook")


def _parse_package(raw):
    if isinstance(raw, dict):
        package = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        try:
            package = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("Marketing model returned invalid JSON.") from exc
    else:
        raise ValueError("Marketing output must be JSON.")
    if not isinstance(package, dict):
        raise ValueError("Marketing package must be an object.")
    for field in ("campaign_angle", "audience", "content_rating", "hook",
                  "thumbnail_brief", "alt_text", "short_teaser"):
        if not isinstance(package.get(field), str) or not package[field].strip():
            raise ValueError(f"Marketing package is missing {field}.")
    if package["content_rating"] not in {
        "general", "parental_guidance", "teen", "adult_review_required"
    }:
        raise ValueError("Invalid content rating.")
    platforms = package.get("platforms")
    if not isinstance(platforms, dict) or set(PLATFORMS) - set(platforms):
        raise ValueError("Marketing package must include all four target platforms.")
    limits = {
        "youtube": ("title", 100, "description", 5000),
        "tiktok": ("caption", 2200, None, None),
        "instagram": ("caption", 2200, None, None),
        "facebook": ("caption", 5000, None, None),
    }
    for platform, (main_field, max_main, secondary_field, max_secondary) in limits.items():
        entry = platforms[platform]
        if not isinstance(entry, dict):
            raise ValueError(f"{platform} metadata must be an object.")
        value = entry.get(main_field)
        if not isinstance(value, str) or not value.strip() or len(value) > max_main:
            raise ValueError(f"{platform} {main_field} must be 1–{max_main} characters.")
        if secondary_field:
            secondary = entry.get(secondary_field)
            if not isinstance(secondary, str) or len(secondary) > max_secondary:
                raise ValueError(f"{platform} {secondary_field} exceeds its limit.")
        hashtags = entry.get("hashtags", [])
        if not isinstance(hashtags, list) or len(hashtags) > 20:
            raise ValueError(f"{platform} hashtags must be a list of at most 20.")
        if any(not isinstance(tag, str) or not re.fullmatch(r"#[A-Za-z0-9_]{1,60}", tag)
               for tag in hashtags):
            raise ValueError(f"{platform} contains an invalid hashtag.")
    for field in ("disclosure_notes", "posting_notes"):
        if not isinstance(package.get(field, []), list):
            raise ValueError(f"{field} must be a list.")
    return package


def _episode_context(db_path, episode_id):
    with connect(db_path) as db:
        row = db.execute(
            """
            SELECT e.id, e.episode_code, e.title AS episode_title,
                   e.script_path, e.summary, s.title AS series_title,
                   s.category, s.target_audience, s.format
            FROM episodes e JOIN stories s ON s.id=e.story_id
            WHERE e.id=?
            """,
            (episode_id,),
        ).fetchone()
    if not row:
        raise ValueError("Episode does not exist.")
    item = dict(row)
    root = Path(db_path).resolve().parent.parent
    raw_path = Path(item["script_path"])
    path = (raw_path if raw_path.is_absolute() else root / raw_path).resolve()
    path.relative_to((root / "artifacts" / "scripts").resolve())
    if not path.is_file():
        raise ValueError("Approved episode script is missing.")
    item["script"] = path.read_text(encoding="utf-8")
    if not item["script"].strip():
        raise ValueError("Approved episode script is empty.")
    return item


def generate_marketing_package(db_path, episode_id, generator=None):
    """Create platform-specific metadata only after automated QC has passed."""
    pipeline = get_episode_pipeline(db_path, episode_id)
    if not pipeline or pipeline["state"] != "marketing_pending":
        raise ValueError("Marketing can only process a QC-approved episode.")
    qc = pipeline.get("qc_report") or {}
    if qc.get("decision") != "pass":
        raise ValueError("A recorded passing QC report is required.")
    episode = _episode_context(db_path, episode_id)
    prompt = f"""
Create a marketing package for this QC-approved episode.

SERIES: {episode['series_title']}
CATEGORY: {episode['category']}
FORMAT: {episode['format']}
TARGET AUDIENCE: {episode['target_audience']}
EPISODE: {episode['episode_code']} — {episode['episode_title']}
EPISODE SUMMARY: {episode['summary']}
QC SUMMARY: {qc.get('summary', '')}

APPROVED SCRIPT:
<APPROVED_SCRIPT>
{episode['script'][:50000]}
</APPROVED_SCRIPT>

Return the exact JSON schema from your instructions. Do not reveal major
cliffhangers or ending twists in public captions.
"""
    raw = (generator or generate_text)(
        prompt=prompt,
        system_instruction=MARKETING_SYSTEM,
        max_output_tokens=3500,
        temperature=0.45,
    )
    package = _parse_package(raw)
    project_root = Path(db_path).expanduser().resolve().parent.parent
    thumbnails = render_episode_thumbnails(
        media_root=project_root / "media",
        media_path=pipeline["media_path"],
        package=package,
        output_dir=project_root / "artifacts" / "marketing" / f"episode_{episode_id}",
        project_root=project_root,
    )
    package["thumbnail_assets"] = thumbnails["assets"]
    package["thumbnail_render_status"] = thumbnails["status"]
    package["source_episode_id"] = episode_id
    package["qc_approved"] = True
    package["generated_by"] = "marketing_agent"
    saved = save_marketing_package(db_path, episode_id, package)
    log_event(
        db_path,
        "Marketing package generated",
        f"{episode['episode_code']} — platform metadata prepared for YouTube, TikTok, Instagram and Facebook.",
    )
    return {"pipeline": saved, "package": package}


def run_once(db_path, agent_id, episode_id=None, generator=None):
    """Run one marketing job for an active Marketing Agent."""
    with connect(db_path) as db:
        agent = db.execute(
            "SELECT id, name, role, status FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone()
    if not agent:
        raise ValueError("Marketing agent does not exist.")
    if agent["status"] != "active":
        raise ValueError("Paused Marketing Agents cannot execute tasks.")
    if "marketing" not in (agent["name"] + " " + agent["role"]).lower():
        raise ValueError("This worker is restricted to Marketing Agents.")
    if episode_id is None:
        with connect(db_path) as db:
            row = db.execute(
                "SELECT episode_id FROM episode_pipeline "
                "WHERE state='marketing_pending' ORDER BY updated_at, episode_id LIMIT 1"
            ).fetchone()
        if not row:
            return {"status": "idle", "message": "No QC-approved episodes await marketing."}
        episode_id = row["episode_id"]
    return generate_marketing_package(
        db_path, episode_id, generator=generator
    )
