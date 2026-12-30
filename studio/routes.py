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
