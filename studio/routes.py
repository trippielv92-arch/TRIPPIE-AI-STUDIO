import re
from flask import Blueprint, current_app, render_template, request, redirect, url_for, flash, jsonify
from .db import connect, log_event
from .ai_service import ask_ceo

bp = Blueprint("main", __name__)

CATEGORIES = [
    "Drama shorts", "Kids cartoons", "Realistic human drama", "Realistic comedy",
    "Mixed entertainment", "Talking animals", "Talking vehicles", "Fantasy / superheroes",
    "Educational stories", "Other"
]
STATUSES = ["idea", "script_ready", "queued", "in_production", "awaiting_qa", "approved", "rejected", "published"]

def db():
    return connect(current_app.config["DATABASE"])

def build_agent_proposal(prompt):
    """A deterministic starter planner. Connect an LLM later; no API provider is selected yet."""
    text = prompt.strip()
    low = text.lower()
    if not text:
        return None
    known = [
        ("TikTok", "TikTok platform manager", "TikTok account authorization; developer app; approved publishing and analytics permissions"),
        ("YouTube", "YouTube platform manager", "Google OAuth; YouTube Data API and eligible YouTube Analytics access"),
        ("Instagram", "Instagram platform manager", "Professional Instagram account; Meta app; approved publishing and insights permissions"),
        ("Facebook", "Facebook platform manager", "Facebook Page; Meta app; approved publishing and insights permissions"),
        ("quality", "Video quality inspector", "Access to generated video files and a configured inspection capability"),
        ("analytics", "Content analytics agent", "Authorized platform analytics access or manually imported performance data"),
        ("cartoon", "Cartoon production specialist", "Cartoon style guide; character references; access to the studio's single configured video generator"),
        ("drama", "Drama production specialist", "Drama style guide; character bible; access to the studio's single configured video generator"),
    ]
    match = next((x for x in known if x[0].lower() in low), None)
    if match:
        name, role, req = match
    else:
        words = re.findall(r"[A-Za-z0-9]+", text)
        label = " ".join(words[:4]).title() or "Custom Agent"
        name, role, req = label, "Custom agent", "Define required tools, data access and permissions before activation"
    capabilities = " ".join([
        "Proposed from owner instruction.",
        "Must follow least-privilege access.",
        "Must not claim external actions succeeded without confirmation."
    ])
    return {
        "name": name if name.lower().endswith("agent") else name + " Agent",
        "role": role,
        "instructions": text,
        "capabilities": capabilities,
        "requirements": req
    }

@bp.route("/")
def dashboard():
    with db() as conn:
        agents = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
        videos = conn.execute("SELECT * FROM videos ORDER BY id DESC LIMIT 8").fetchall()
        counts = {s: conn.execute("SELECT COUNT(*) FROM videos WHERE status=?", (s,)).fetchone()[0] for s in STATUSES}
        activity = conn.execute("SELECT * FROM activity ORDER BY id DESC LIMIT 8").fetchall()
        proposal_count = conn.execute("SELECT COUNT(*) FROM proposals WHERE status='awaiting_approval'").fetchone()[0]
    return render_template("dashboard.html", agents=agents, videos=videos, counts=counts,
                           activity=activity, proposal_count=proposal_count)

@bp.route("/agents")
def agents():
    with db() as conn:
        rows = conn.execute("SELECT * FROM agents ORDER BY id").fetchall()
        proposals = conn.execute("SELECT * FROM proposals WHERE status='awaiting_approval' ORDER BY id DESC").fetchall()
    return render_template("agents.html", agents=rows, proposals=proposals)

@bp.route("/ceo", methods=["GET", "POST"])
def ceo():
    if request.method == "POST":
        message = request.form.get("message", "").strip()

        if not message:
            flash("Enter a message for the CEO.", "error")
            return redirect(url_for("main.ceo"))

        if len(message) > 10000:
            flash("Your message is too long. Maximum 10,000 characters.", "error")
            return redirect(url_for("main.ceo"))

        try:
            with db() as conn:
                history_rows = conn.execute(
                    "SELECT role, content FROM ceo_messages "
                    "ORDER BY id DESC LIMIT 20"
                ).fetchall()

                history = [
                    {
                        "role": "user" if row["role"] == "user" else "model",
                        "content": row["content"]
                    }
                    for row in reversed(history_rows)
                ]

                agents = conn.execute(
                    "SELECT name, role, status FROM agents ORDER BY id"
                ).fetchall()

                videos = conn.execute(
                    "SELECT title, category, status FROM videos "
                    "ORDER BY id DESC LIMIT 10"
                ).fetchall()

                proposals = conn.execute(
                    "SELECT name, role, status FROM proposals "
                    "WHERE status='awaiting_approval' ORDER BY id DESC"
                ).fetchall()

                context = {
                    "agents": [dict(row) for row in agents],
                    "recent_videos": [dict(row) for row in videos],
                    "pending_agent_proposals": [dict(row) for row in proposals]
                }

                answer = ask_ceo(
                    message,
                    history=history,
                    studio_context=context
                )

                conn.execute(
                    "INSERT INTO ceo_messages(role, content) VALUES('user', ?)",
                    (message,)
                )
                conn.execute(
                    "INSERT INTO ceo_messages(role, content) VALUES('assistant', ?)",
                    (answer,)
                )
                conn.commit()

            log_event(
                current_app.config["DATABASE"],
                "CEO conversation",
                "Owner sent a message; Gemini returned a response."
            )

        except Exception as exc:
            current_app.logger.exception("CEO Gemini request failed")
            flash(
                "Gemini could not answer this message. "
                f"Error: {type(exc).__name__}. Your message was not saved.",
                "error"
            )

        return redirect(url_for("main.ceo"))

    with db() as conn:
        rows = conn.execute(
            "SELECT role, content, created_at FROM ceo_messages ORDER BY id"
        ).fetchall()

    return render_template("ceo.html", chat_history=rows)

@bp.route("/proposals/<int:proposal_id>/approve", methods=["POST"])
def approve_proposal(proposal_id):
    with db() as conn:
        p = conn.execute("SELECT * FROM proposals WHERE id=? AND status='awaiting_approval'", (proposal_id,)).fetchone()
        if not p:
            flash("That proposal is no longer awaiting approval.", "error")
            return redirect(url_for("main.agents"))
        cur = conn.execute(
            "INSERT INTO agents(name,role,instructions,capabilities,status) VALUES(?,?,?,?,?)",
            (p["name"], p["role"], p["instructions"], p["capabilities"], "paused")
        )
        conn.execute("UPDATE proposals SET status='approved' WHERE id=?", (proposal_id,))
        conn.commit()
        new_id = cur.lastrowid
    log_event(current_app.config["DATABASE"], "Agent created with owner approval", f"{p['name']} (agent #{new_id})")
    flash(f"{p['name']} created in paused state. Configure its tools and permissions before activation.", "success")
    return redirect(url_for("main.agents"))

@bp.route("/proposals/<int:proposal_id>/reject", methods=["POST"])
def reject_proposal(proposal_id):
    with db() as conn:
        conn.execute("UPDATE proposals SET status='rejected' WHERE id=? AND status='awaiting_approval'", (proposal_id,))
        conn.commit()
    log_event(current_app.config["DATABASE"], "Agent proposal rejected", f"Proposal #{proposal_id}")
    flash("Proposal rejected.", "success")
    return redirect(url_for("main.agents"))

@bp.route("/agents/<int:agent_id>/toggle", methods=["POST"])
def toggle_agent(agent_id):
    with db() as conn:
        agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
        if not agent:
            flash("Agent not found.", "error")
        elif agent["name"] == "CEO Agent":
            flash("The CEO cannot be paused from this screen.", "error")
        else:
            new_status = "active" if agent["status"] != "active" else "paused"
            conn.execute("UPDATE agents SET status=? WHERE id=?", (new_status, agent_id))
            conn.commit()
            log_event(current_app.config["DATABASE"], "Agent status changed", f"{agent['name']}: {new_status}")
            flash(f"{agent['name']} is now {new_status}.", "success")
    return redirect(url_for("main.agents"))

@bp.route("/agents/<int:agent_id>/delete", methods=["POST"])
def delete_agent(agent_id):
    with db() as conn:
        agent = conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
        if not agent:
            flash("Agent not found.", "error")
        elif agent["name"] == "CEO Agent":
            flash("The CEO agent is protected and cannot be deleted.", "error")
        else:
            conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
            conn.commit()
            log_event(current_app.config["DATABASE"], "Agent deleted", agent["name"])
            flash(f"{agent['name']} deleted.", "success")
    return redirect(url_for("main.agents"))

@bp.route("/production")
def production():
    with db() as conn:
        videos = conn.execute("SELECT * FROM videos ORDER BY id DESC").fetchall()
        active = conn.execute("SELECT * FROM videos WHERE status='in_production' ORDER BY id LIMIT 1").fetchone()
        queued = conn.execute("SELECT COUNT(*) FROM videos WHERE status='queued'").fetchone()[0]
    return render_template("production.html", videos=videos, categories=CATEGORIES, active=active, queued=queued)

@bp.route("/videos/new", methods=["POST"])
def new_video():
    title = request.form.get("title", "").strip()
    category = request.form.get("category", "").strip()
    script = request.form.get("script", "").strip()
    if not title or category not in CATEGORIES:
        flash("Add a title and choose a valid category.", "error")
        return redirect(url_for("main.production"))
    with db() as conn:
        # Sequential queue: only one item can enter production at a time.
        conn.execute(
            "INSERT INTO videos(title,category,script,status) VALUES(?,?,?,'queued')",
            (title, category, script)
        )
        conn.commit()
    log_event(current_app.config["DATABASE"], "Video added to queue", f"{title} — {category}")
    flash("Video added to the production queue. Only one video is processed at a time.", "success")
    return redirect(url_for("main.production"))

@bp.route("/videos/<int:video_id>/status", methods=["POST"])
def update_video_status(video_id):
    status = request.form.get("status")
    if status in {"approved", "published"}:
        flash(
            "Approval and publication cannot be set through the general status form.",
            "error",
        )
        return redirect(url_for("main.production"))

    if status not in STATUSES:
        flash("Invalid status.", "error")
        return redirect(url_for("main.production"))
    with db() as conn:
        row = conn.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
        if not row:
            flash("Video not found.", "error")
        else:
            if status == "in_production":
                existing = conn.execute("SELECT id FROM videos WHERE status='in_production' AND id<>?", (video_id,)).fetchone()
                if existing:
                    flash("Another video is already in production. Finish it before starting another.", "error")
                    return redirect(url_for("main.production"))
                # Only the first queued item may be started.
                first = conn.execute("SELECT id FROM videos WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
                if first and first["id"] != video_id:
                    flash("Videos must be processed in queue order.", "error")
                    return redirect(url_for("main.production"))
            conn.execute("UPDATE videos SET status=?, updated_at=CURRENT_TIMESTAMP WHERE id=?", (status, video_id))
            conn.commit()
    log_event(current_app.config["DATABASE"], "Video status changed", f"Video #{video_id}: {status}")
    flash("Video status updated.", "success")
    return redirect(url_for("main.production"))

@bp.route("/videos/<int:video_id>/qa", methods=["POST"])
def qa_video(video_id):
    try:
        score = int(request.form.get("qa_score", "0"))
    except ValueError:
        score = 0
    notes = request.form.get("qa_notes", "").strip()
    critical_fail = request.form.get("critical_fail") == "yes"
    if not 0 <= score <= 100:
        flash("QA score must be between 0 and 100.", "error")
        return redirect(url_for("main.production"))
    with db() as conn:
        row = conn.execute(
            "SELECT id, status FROM videos WHERE id=?",
            (video_id,),
        ).fetchone()

        if not row:
            flash("Video not found.", "error")
            return redirect(url_for("main.production"))

        # A failed review can reject a video. A passing score only records
        # the review; it cannot approve the video or authorize publication.
        status = (
            "rejected"
            if critical_fail or score < 85
            else row["status"]
        )

        conn.execute(
            """
            UPDATE videos
            SET qa_score=?, qa_notes=?, status=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (score, notes, status, video_id),
        )
        conn.commit()

    log_event(
        current_app.config["DATABASE"],
        "Marketing QA review",
        f"Video #{video_id}: score {score}; status remains {status}; {notes}",
    )

    if status == "rejected":
        flash("Video rejected by manual QA review.", "warning")
    else:
        flash(
            "QA score recorded. Approval still requires separate review and authorization.",
            "success",
        )
    return redirect(url_for("main.production"))

@bp.route("/settings")
def settings():
    return render_template("settings.html")

@bp.route("/health")
def health():
    return jsonify({"status": "ok", "application": "TRIPPIE_AI_STUDIO", "mode": "local prototype",
                    "video_generator": "not configured", "publishing": "not connected"})


# Creative development dashboard — story planning and human review.
from pathlib import Path

from .series_manager import (
    get_story, list_stories, list_episodes, get_episode,
    set_episode_status,
)
from .task_manager import create_task
from .series_worker import run_once as run_series_worker
from .story_engine import generate_master_story
from .episode_writer import generate_episode_script


def _creative_root():
    return Path(current_app.config["DATABASE"]).resolve().parent.parent


def _safe_creative_document(raw_path):
    """Resolve a stored creative artifact and reject paths outside this project."""
    if not raw_path:
        raise ValueError("The requested creative document has not been generated.")
    root = _creative_root()
    path = Path(raw_path).resolve()
    if root not in path.parents:
        raise ValueError("The creative document path is outside the studio workspace.")
    if not path.is_file():
        raise ValueError("The creative document is missing from the studio workspace.")
    return path


@bp.route("/creative")
def creative():
    stories = list_stories(current_app.config["DATABASE"])
    return render_template("creative.html", stories=stories, categories=CATEGORIES)


@bp.route("/creative/stories", methods=["POST"])
def create_creative_story():
    title = request.form.get("title", "").strip()
    category = request.form.get("category", "").strip()
    premise = request.form.get("premise", "").strip()
    audience = request.form.get("target_audience", "General audience").strip()
    series_format = request.form.get("format", "Episodic").strip()
    try:
        episode_count = int(request.form.get("planned_episode_count", "0"))
    except (TypeError, ValueError):
        episode_count = 0
    requirements_text = request.form.get("requirements", "").strip()
    requirements = [line.strip() for line in requirements_text.splitlines() if line.strip()]

    if not title or len(title) > 160 or category not in CATEGORIES or not premise:
        flash("Enter a title, valid category and clear series premise.", "error")
        return redirect(url_for("main.creative"))
    if not 1 <= episode_count <= 100:
        flash("Plan between 1 and 100 episodes.", "error")
        return redirect(url_for("main.creative"))
    if len(premise) > 5000 or any(len(item) > 2000 for item in requirements):
        flash("The premise or a creative requirement is too long.", "error")
        return redirect(url_for("main.creative"))

    try:
        with db() as conn:
            thinker = conn.execute(
                "SELECT id, status FROM agents WHERE id=2"
            ).fetchone()
        if not thinker or thinker["status"] != "active":
            raise ValueError("Thinker Agent is paused or unavailable. No agent was activated.")
        task_id = create_task(
            current_app.config["DATABASE"],
            task_type="series_planning",
            title=f"Plan series: {title}",
            description="Owner-requested series bible and complete episode roadmap.",
            payload={
                "title": title,
                "category": category,
                "premise": premise,
                "target_audience": audience,
                "format": series_format,
                "planned_episode_count": episode_count,
                "requirements": requirements,
            },
            assigned_agent_id=2,
            priority=70,
            max_retries=1,
            created_by="owner_dashboard",
        )
        result = run_series_worker(current_app.config["DATABASE"], agent_id=2, task_id=task_id)
        if result.get("status") != "completed":
            detail = result.get("error") or result.get("message") or "Planning task did not complete."
            flash(f"Series planning did not complete: {detail}", "error")
            return redirect(url_for("main.creative"))
        story_id = result.get("story_id")
        if not story_id:
            raise RuntimeError("Planning completed without a verifiable story ID.")
        log_event(
            current_app.config["DATABASE"],
            "Series plan generated",
            f"{title}; task #{task_id}; story #{story_id}; {episode_count} episodes",
        )
        flash("Series created. Its bible and complete episode roadmap are saved for review.", "success")
        return redirect(url_for("main.creative_story", story_id=story_id))
    except Exception as exc:
        current_app.logger.exception("Creative series planning failed")
        flash(f"Series planning failed ({type(exc).__name__}). Check the task record and Gemini connection.", "error")
        return redirect(url_for("main.creative"))


@bp.route("/creative/stories/<int:story_id>")
def creative_story(story_id):
    story = get_story(current_app.config["DATABASE"], story_id)
    if not story:
        flash("Series not found.", "error")
        return redirect(url_for("main.creative"))
    from .production_pipeline import get_episode_pipeline
    episodes = list_episodes(current_app.config["DATABASE"], story_id)
    for episode in episodes:
        episode["pipeline"] = get_episode_pipeline(
            current_app.config["DATABASE"], episode["id"]
        )
        episode["script_text"] = ""
        if episode.get("script_path"):
            try:
                episode["script_text"] = _safe_creative_document(episode["script_path"]).read_text(encoding="utf-8")
            except (OSError, ValueError):
                episode["script_text"] = ""
    master_text = ""
    bible_text = ""
    roadmap_text = ""
    try:
        if story.get("master_story_path"):
            master_text = _safe_creative_document(story["master_story_path"]).read_text(encoding="utf-8")
        if story.get("series_bible_path"):
            bible_text = _safe_creative_document(story["series_bible_path"]).read_text(encoding="utf-8")
        roadmap_path = _creative_root() / "artifacts" / "stories" / story["story_code"] / "episode_roadmap.md"
        if roadmap_path.is_file():
            roadmap_text = roadmap_path.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        flash(f"One creative artifact could not be opened: {exc}", "error")
    return render_template(
        "creative_story.html",
        story=story,
        episodes=episodes,
        master_text=master_text,
        bible_text=bible_text,
        roadmap_text=roadmap_text,
    )


@bp.route("/creative/stories/<int:story_id>/master/generate", methods=["POST"])
def generate_creative_master(story_id):
    story = get_story(current_app.config["DATABASE"], story_id)
    if not story:
        flash("Series not found.", "error")
        return redirect(url_for("main.creative"))
    try:
        result = generate_master_story(
            current_app.config["DATABASE"],
            story_id,
            output_root=str(_creative_root() / "artifacts" / "stories"),
        )
        log_event(current_app.config["DATABASE"], "Master story generated", f"Story #{story_id}; {result['character_count']} characters")
        flash("Master story generated. It remains unreviewed until you explicitly review and save approval.", "success")
    except Exception as exc:
        current_app.logger.exception("Master story generation failed")
        flash(f"Master story generation failed: {type(exc).__name__}: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


@bp.route("/creative/stories/<int:story_id>/master/save", methods=["POST"])
def save_creative_master(story_id):
    story = get_story(current_app.config["DATABASE"], story_id)
    content = request.form.get("master_story", "")
    if not story or not story.get("master_story_path"):
        flash("Generate the master story before editing it.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    if not content.strip() or len(content) > 250000:
        flash("Master story must contain text and stay under 250,000 characters.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    try:
        path = _safe_creative_document(story["master_story_path"])
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(content.rstrip() + "\n", encoding="utf-8")
        temporary.replace(path)
        with db() as conn:
            conn.execute(
                "UPDATE stories SET master_story_reviewed=0, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (story_id,),
            )
            conn.commit()
        log_event(current_app.config["DATABASE"], "Master story edited", f"Story #{story_id}; review reset")
        flash("Master story saved. Its review status was reset; review it again before scripting episodes.", "success")
    except (OSError, ValueError) as exc:
        flash(f"Could not save master story: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


@bp.route("/creative/stories/<int:story_id>/master/review", methods=["POST"])
def review_creative_master(story_id):
    story = get_story(current_app.config["DATABASE"], story_id)
    if not story or not story.get("master_story_path"):
        flash("A generated master story is required before review.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    try:
        path = _safe_creative_document(story["master_story_path"])
        if not path.read_text(encoding="utf-8").strip():
            raise ValueError("The master story is empty.")
        with db() as conn:
            conn.execute(
                "UPDATE stories SET master_story_reviewed=1, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (story_id,),
            )
            conn.commit()
        log_event(current_app.config["DATABASE"], "Master story human review recorded", f"Story #{story_id}")
        flash("Master story marked as human-reviewed. You can now generate episode scripts.", "success")
    except (OSError, ValueError) as exc:
        flash(f"Master story review was not recorded: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


@bp.route("/creative/stories/<int:story_id>/episodes/<int:episode_id>/generate", methods=["POST"])
def generate_creative_episode(story_id, episode_id):
    story = get_story(current_app.config["DATABASE"], story_id)
    episode = get_episode(current_app.config["DATABASE"], episode_id)
    if not story or not episode or episode["story_id"] != story_id:
        flash("Series or episode not found.", "error")
        return redirect(url_for("main.creative"))
    if not story.get("master_story_reviewed"):
        flash("Review and mark the master story as reviewed before generating episode scripts.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    try:
        result = generate_episode_script(
            current_app.config["DATABASE"],
            story_id,
            episode["episode_number"],
            output_root=str(_creative_root() / "artifacts" / "scripts"),
        )
        log_event(current_app.config["DATABASE"], "Episode script generated", f"Story #{story_id}; episode {episode['episode_number']}; {result['scene_count']} scenes")
        flash(f"Episode {episode['episode_number']} script generated with {result['scene_count']} scenes and {result['dialogue_line_count']} dialogue lines. Human review is still required.", "success")
    except Exception as exc:
        current_app.logger.exception("Episode script generation failed")
        flash(f"Episode script generation failed: {type(exc).__name__}: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


@bp.route("/creative/stories/<int:story_id>/episodes/<int:episode_id>/produce", methods=["POST"])
def queue_episode_production(story_id, episode_id):
    story = get_story(current_app.config["DATABASE"], story_id)
    episode = get_episode(current_app.config["DATABASE"], episode_id)
    if not story or not episode or episode["story_id"] != story_id:
        flash("Series or episode not found.", "error")
        return redirect(url_for("main.creative"))
    if not story.get("master_story_reviewed") or not (episode.get("human_reviewed") or episode.get("autonomous_approved")):
        flash("The master story and episode script must be human-reviewed or explicitly approved by autonomous mode before queuing production.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    prompt = request.form.get("generation_prompt", "").strip()
    if not prompt:
        prompt = (
            "Create a cinematic, scene-by-scene adaptation of the approved script. "
            "Preserve the established character designs, voices, locations, story continuity "
            "and cliffhanger. Use direct character dialogue, with no external narrator."
        )
    if len(prompt) > 12000:
        flash("The generation prompt must stay under 12,000 characters.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    try:
        from .production_pipeline import start_episode_generation
        pipeline = start_episode_generation(
            current_app.config["DATABASE"], episode_id, prompt
        )
        log_event(
            current_app.config["DATABASE"],
            "Episode queued for video generation",
            f"Story #{story_id}; episode {episode['episode_number']}; pipeline #{pipeline['id']}",
        )
        flash(
            "Episode queued. The provider-neutral production worker is ready, "
            "but actual AI footage generation remains unavailable until a provider adapter is connected.",
            "success",
        )
    except Exception as exc:
        flash(f"Episode could not be queued: {type(exc).__name__}: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


@bp.route("/creative/stories/<int:story_id>/episodes/<int:episode_id>/save", methods=["POST"])
def save_creative_episode(story_id, episode_id):
    episode = get_episode(current_app.config["DATABASE"], episode_id)
    content = request.form.get("script", "")
    if not episode or episode["story_id"] != story_id or not episode.get("script_path"):
        flash("A generated episode script is required before editing.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    if not content.strip() or len(content) > 250000:
        flash("Episode script must contain text and stay under 250,000 characters.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    try:
        path = _safe_creative_document(episode["script_path"])
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(content.rstrip() + "\n", encoding="utf-8")
        temporary.replace(path)
        with db() as conn:
            conn.execute(
                "UPDATE episodes SET human_reviewed=0, autonomous_approved=0, status='script_ready', updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (episode_id,),
            )
            conn.commit()
        log_event(current_app.config["DATABASE"], "Episode script edited", f"Story #{story_id}; episode {episode['episode_number']}; review reset")
        flash("Episode script saved. Its human-review status was reset.", "success")
    except (OSError, ValueError) as exc:
        flash(f"Could not save episode script: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


@bp.route("/creative/stories/<int:story_id>/episodes/<int:episode_id>/review", methods=["POST"])
def review_creative_episode(story_id, episode_id):
    episode = get_episode(current_app.config["DATABASE"], episode_id)
    if not episode or episode["story_id"] != story_id or not episode.get("script_path"):
        flash("A saved episode script is required before review.", "error")
        return redirect(url_for("main.creative_story", story_id=story_id))
    try:
        _safe_creative_document(episode["script_path"])
        set_episode_status(
            current_app.config["DATABASE"],
            episode_id,
            "script_ready",
            human_reviewed=True,
        )
        log_event(current_app.config["DATABASE"], "Episode script human review recorded", f"Story #{story_id}; episode {episode['episode_number']}")
        flash("Episode script marked as human-reviewed. This is not video QA or production approval.", "success")
    except (OSError, ValueError) as exc:
        flash(f"Episode review was not recorded: {exc}", "error")
    return redirect(url_for("main.creative_story", story_id=story_id))


# Owner reports and notification inbox.
from .reporting_worker import (
    list_owner_reports,
    list_notifications,
    mark_notification_read,
)


@bp.route("/reports")
def owner_reports():
    reports = list_owner_reports(current_app.config["DATABASE"])
    notifications = list_notifications(
        current_app.config["DATABASE"], unread_only=True, limit=30
    )
    return render_template(
        "reports.html",
        reports=reports,
        notifications=notifications,
    )


@bp.route("/reports/<int:report_id>")
def owner_report_detail(report_id):
    with db() as conn:
        report = conn.execute(
            "SELECT * FROM owner_reports WHERE id=?",
            (report_id,),
        ).fetchone()
    if not report:
        flash("Report not found.", "error")
        return redirect(url_for("main.owner_reports"))
    root = Path(current_app.config["DATABASE"]).resolve().parent.parent
    path = Path(report["report_path"]).resolve()
    try:
        path.relative_to((root / "artifacts" / "reports").resolve())
    except ValueError:
        flash("Report path is outside the approved reports directory.", "error")
        return redirect(url_for("main.owner_reports"))
    if not path.is_file():
        flash("Report file is missing from the workspace.", "error")
        return redirect(url_for("main.owner_reports"))
    return render_template(
        "report_detail.html",
        report=report,
        report_content=path.read_text(encoding="utf-8"),
    )


@bp.route("/notifications/<int:notification_id>/read", methods=["POST"])
def read_owner_notification(notification_id):
    if mark_notification_read(
        current_app.config["DATABASE"], notification_id
    ):
        flash("Notification marked as read.", "success")
    else:
        flash("Notification was already read or no longer exists.", "info")
    return redirect(url_for("main.owner_reports"))
