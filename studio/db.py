import sqlite3
from pathlib import Path


class ClosingConnection(sqlite3.Connection):
    """SQLite connection that closes after a context-manager block."""

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def connect(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        db_path,
        factory=ClosingConnection,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db(db_path):
    with connect(db_path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS agents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            instructions TEXT NOT NULL,
            capabilities TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'paused',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            instructions TEXT NOT NULL,
            capabilities TEXT NOT NULL DEFAULT '',
            requirements TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'awaiting_approval',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            format TEXT NOT NULL DEFAULT 'vertical_short',
            platform_targets TEXT NOT NULL DEFAULT 'TikTok, YouTube Shorts, Instagram Reels, Facebook Reels',
            status TEXT NOT NULL DEFAULT 'idea',
            script TEXT NOT NULL DEFAULT '',
            generator TEXT NOT NULL DEFAULT 'Single provider (not configured)',
            qa_score INTEGER,
            qa_notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS ceo_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """)
        # Safely extend existing video records without deleting data.
        video_columns = {
            row["name"]
            for row in db.execute("PRAGMA table_info(videos)").fetchall()
        }

        evidence_columns = {
            "media_path": "TEXT",
            "media_verified_at": "TEXT",
            "technical_qa_status": "TEXT NOT NULL DEFAULT 'not_checked'",
            "technical_qa_notes": "TEXT NOT NULL DEFAULT ''",
            "creative_review_status": "TEXT NOT NULL DEFAULT 'not_reviewed'",
            "creative_reviewed_at": "TEXT",
            "creative_review_notes": "TEXT NOT NULL DEFAULT ''",
            "owner_approved_at": "TEXT",
            "publish_confirmed_at": "TEXT",
            "publish_reference": "TEXT NOT NULL DEFAULT ''",
        }

        for column, definition in evidence_columns.items():
            if column not in video_columns:
                db.execute(
                    f"ALTER TABLE videos ADD COLUMN {column} {definition}"
                )

        count = db.execute("SELECT COUNT(*) FROM agents").fetchone()[0]
        if count == 0:
            starter_agents = [
                ("CEO Agent", "Studio orchestrator", "Coordinates the studio, proposes agents, assigns work and reports status. Must request owner approval before creating or deleting agents, enabling paid services, or granting account permissions.", "agent planning; task coordination; reporting", "active"),
                ("Thinker Agent", "Creative development", "Develops concepts, scripts, dialogue and video prompts across all entertainment categories. Uses one configured video generator through the producer workflow.", "ideas; scripts; prompts", "active"),
                ("Video Producer", "Single-provider production", "Produces one video at a time using the single configured video-generation provider. Never claims a video was generated unless an actual output file is present.", "production queue; media files", "paused"),
                ("Marketing & QA", "Quality inspection", "Checks visual quality, required character participation, dialogue, lip-sync where applicable, sound, continuity, suitability and ending. Rejects critical failures. Can approve only after checks.", "video review; approval; revision requests", "active"),
                ("Distribution Manager", "Publishing coordination", "Prepares platform-specific publishing packages and hands approved videos to authorized platform integrations. Never claims publication without confirmation.", "publishing queue; captions; platform routing", "paused"),
                ("Analytics Agent", "Performance analysis", "Compares performance by category and platform using available analytics, including views, retention, engagement and follower growth.", "analytics; weekly reports", "paused"),
                ("Communications Agent", "Studio reporting", "Prepares progress alerts and daily or weekly studio reports from recorded activity.", "reports; notifications", "active"),
            ]
            db.executemany(
                "INSERT INTO agents(name,role,instructions,capabilities,status) VALUES(?,?,?,?,?)",
                starter_agents
            )
        db.commit()

    # Add the task-engine schema without replacing existing studio tables.
    from .task_manager import init_task_schema
    init_task_schema(db_path)

    from .series_manager import init_series_schema
    init_series_schema(db_path)

    # Production state tables depend on the story/episode schema above.
    from .production_pipeline import init_pipeline_schema
    init_pipeline_schema(db_path)

    from .social_publishing_worker import init_distribution_schema
    init_distribution_schema(db_path)


def log_event(db_path, event, details=""):
    with connect(db_path) as db:
        db.execute("INSERT INTO activity(event, details) VALUES(?,?)", (event, details))
        db.commit()
