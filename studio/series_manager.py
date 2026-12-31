"""Series, episode, continuity and ordered production management."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .db import connect


EPISODE_STATUSES = {
    "planned",
    "script_pending",
    "script_ready",
    "qa_pending",
    "qa_passed",
    "qa_rejected",
    "production_queued",
    "producing",
    "produced",
    "failed",
    "held",
}

STORY_STATUSES = {
    "planning",
    "scripting",
    "in_production",
    "completed",
    "held",
    "cancelled",
}


def _json(value):
    try:
        return json.dumps(
            value if value is not None else {},
            ensure_ascii=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Data must be JSON-serializable.") from exc


def init_series_schema(db_path="data/studio.db"):
    """Create the series schema safely; existing records are preserved."""
    with closing(connect(db_path)) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS stories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            story_code TEXT UNIQUE,
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            format TEXT NOT NULL DEFAULT 'episodic',
            target_audience TEXT NOT NULL DEFAULT '',
            planned_episode_count INTEGER NOT NULL,
            master_story_path TEXT NOT NULL DEFAULT '',
            series_bible_path TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planning',
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            story_id INTEGER NOT NULL,
            episode_number INTEGER NOT NULL,
            episode_code TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            source_start_line INTEGER NOT NULL,
            source_end_line INTEGER NOT NULL,
            script_path TEXT NOT NULL DEFAULT '',
            script_artifact_id INTEGER,
            summary TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned',
            human_reviewed INTEGER NOT NULL DEFAULT 0,
            autonomous_approved INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(story_id, episode_number),
            FOREIGN KEY(story_id) REFERENCES stories(id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS story_continuity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            story_id INTEGER NOT NULL,
            episode_number INTEGER NOT NULL,
            continuity_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(story_id, episode_number),
            FOREIGN KEY(story_id) REFERENCES stories(id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS production_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            episode_id INTEGER NOT NULL UNIQUE,
            queue_status TEXT NOT NULL DEFAULT 'queued'
                CHECK(queue_status IN (
                    'queued', 'producing', 'completed', 'failed', 'held'
                )),
            provider TEXT NOT NULL DEFAULT '',
            task_id INTEGER,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(episode_id) REFERENCES episodes(id)
                ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS episode_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            story_id INTEGER NOT NULL,
            episode_id INTEGER,
            event TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(story_id) REFERENCES stories(id)
                ON DELETE CASCADE,
            FOREIGN KEY(episode_id) REFERENCES episodes(id)
                ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_episodes_story_order
        ON episodes(story_id, episode_number);

        CREATE INDEX IF NOT EXISTS idx_production_queue_status
        ON production_queue(queue_status, id);
        """)
        story_columns = {row["name"] for row in db.execute("PRAGMA table_info(stories)").fetchall()}
        if "master_story_reviewed" not in story_columns:
            db.execute("ALTER TABLE stories ADD COLUMN master_story_reviewed INTEGER NOT NULL DEFAULT 0")
        episode_columns = {row["name"] for row in db.execute("PRAGMA table_info(episodes)").fetchall()}
        if "autonomous_approved" not in episode_columns:
            db.execute("ALTER TABLE episodes ADD COLUMN autonomous_approved INTEGER NOT NULL DEFAULT 0")
        db.commit()


def _event(db, story_id, event, details="", episode_id=None):
    db.execute(
        """
        INSERT INTO episode_events(story_id, episode_id, event, details)
        VALUES (?, ?, ?, ?)
        """,
        (story_id, episode_id, event, details),
    )


def create_story(
    db_path,
    title,
    category,
    planned_episode_count,
    format="episodic",
    target_audience="",
    metadata=None,
):
    title = str(title).strip()
    category = str(category).strip()

    if not title or not category:
        raise ValueError("Story title and category are required.")

    if (
        not isinstance(planned_episode_count, int)
        or isinstance(planned_episode_count, bool)
        or planned_episode_count < 1
    ):
        raise ValueError("Episode count must be a positive integer.")

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        cursor = db.execute(
            """
            INSERT INTO stories(
                title, category, format, target_audience,
                planned_episode_count, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                category,
                str(format).strip() or "episodic",
                str(target_audience).strip(),
                planned_episode_count,
                _json(metadata),
            ),
        )
        story_id = cursor.lastrowid
        story_code = f"STORY-{story_id:04d}"

        db.execute(
            "UPDATE stories SET story_code=? WHERE id=?",
            (story_code, story_id),
        )
        _event(db, story_id, "story_created", story_code)
        db.commit()

    return get_story(db_path, story_id)


def get_story(db_path, story_id):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        row = db.execute(
            "SELECT * FROM stories WHERE id=?",
            (story_id,),
        ).fetchone()

    if not row:
        return None

    result = dict(row)
    result["metadata"] = json.loads(result.pop("metadata_json"))
    return result


def list_stories(db_path, status=None):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        if status:
            rows = db.execute(
                "SELECT * FROM stories WHERE status=? ORDER BY id",
                (status,),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM stories ORDER BY id"
            ).fetchall()

    results = []
    for row in rows:
        item = dict(row)
        item["metadata"] = json.loads(item.pop("metadata_json"))
        results.append(item)

    return results


def update_story_status(db_path, story_id, status):
    if status not in STORY_STATUSES:
        raise ValueError("Invalid story status.")

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        cursor = db.execute(
            """
            UPDATE stories
            SET status=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (status, story_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Story does not exist.")

        _event(db, story_id, "story_status_changed", status)
        db.commit()

    return get_story(db_path, story_id)


def register_episode(
    db_path,
    story_id,
    episode_number,
    title,
    source_start_line,
    source_end_line,
    summary="",
):
    if (
        not isinstance(episode_number, int)
        or isinstance(episode_number, bool)
        or episode_number < 1
    ):
        raise ValueError("Episode number must be a positive integer.")

    if (
        not isinstance(source_start_line, int)
        or not isinstance(source_end_line, int)
        or source_start_line < 1
        or source_end_line < source_start_line
    ):
        raise ValueError("Invalid source line range.")

    title = str(title).strip()
    if not title:
        raise ValueError("Episode title is required.")

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")

        story = db.execute(
            "SELECT * FROM stories WHERE id=?",
            (story_id,),
        ).fetchone()

        if not story:
            raise ValueError("Story does not exist.")

        if episode_number > story["planned_episode_count"]:
            raise ValueError("Episode exceeds the planned series length.")

        episode_code = (
            f"{story['story_code']}-E{episode_number:03d}"
        )

        cursor = db.execute(
            """
            INSERT INTO episodes(
                story_id, episode_number, episode_code, title,
                source_start_line, source_end_line, summary
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                story_id,
                episode_number,
                episode_code,
                title,
                source_start_line,
                source_end_line,
                str(summary).strip(),
            ),
        )

        episode_id = cursor.lastrowid
        _event(
            db,
            story_id,
            "episode_registered",
            episode_code,
            episode_id,
        )
        db.commit()

    return get_episode(db_path, episode_id)


def get_episode(db_path, episode_id):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        row = db.execute(
            "SELECT * FROM episodes WHERE id=?",
            (episode_id,),
        ).fetchone()

    return dict(row) if row else None


def list_episodes(db_path, story_id):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        rows = db.execute(
            """
            SELECT * FROM episodes
            WHERE story_id=?
            ORDER BY episode_number
            """,
            (story_id,),
        ).fetchall()

    return [dict(row) for row in rows]


def save_episode_script(
    db_path,
    episode_id,
    script_path,
    artifact_id=None,
    summary="",
):
    script_path = str(script_path).strip()
    if not script_path:
        raise ValueError("A script path is required.")

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")

        episode = db.execute(
            "SELECT * FROM episodes WHERE id=?",
            (episode_id,),
        ).fetchone()

        if not episode:
            raise ValueError("Episode does not exist.")

        if episode["status"] not in {"planned", "script_pending", "failed"}:
            raise ValueError("Episode is not ready for script submission.")

        db.execute(
            """
            UPDATE episodes
            SET script_path=?, script_artifact_id=?, summary=?,
                status='script_ready', human_reviewed=0, autonomous_approved=0,
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (script_path, artifact_id, str(summary).strip(), episode_id),
        )

        _event(
            db,
            episode["story_id"],
            "episode_script_saved",
            script_path,
            episode_id,
        )
        db.commit()

    return get_episode(db_path, episode_id)


def set_episode_status(
    db_path,
    episode_id,
    status,
    human_reviewed=False,
):
    if status not in EPISODE_STATUSES:
        raise ValueError("Invalid episode status.")

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")

        episode = db.execute(
            "SELECT * FROM episodes WHERE id=?",
            (episode_id,),
        ).fetchone()

        if not episode:
            raise ValueError("Episode does not exist.")

        if status == "qa_pending" and not episode["script_path"]:
            raise ValueError("Cannot submit an episode without a script.")

        if status == "qa_passed" and not human_reviewed:
            raise ValueError(
                "Human review confirmation is required for QA approval."
            )

        if status == "production_queued":
            raise ValueError(
                "Use enqueue_episode to enforce production order."
            )

        db.execute(
            """
            UPDATE episodes
            SET status=?, human_reviewed=?,
                autonomous_approved=CASE WHEN ?=1 THEN 0 ELSE autonomous_approved END,
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (
                status,
                1 if human_reviewed else episode["human_reviewed"],
                1 if human_reviewed else 0,
                episode_id,
            ),
        )

        _event(
            db,
            episode["story_id"],
            "episode_status_changed",
            status,
            episode_id,
        )
        db.commit()

    return get_episode(db_path, episode_id)


def approve_episode_autonomously(db_path, episode_id, reason):
    """Record a validated autonomous approval without claiming human review."""
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("An autonomous approval reason is required.")

    init_series_schema(db_path)
    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")
        episode = db.execute(
            """
            SELECT e.*, s.master_story_reviewed
            FROM episodes e JOIN stories s ON s.id=e.story_id
            WHERE e.id=?
            """,
            (episode_id,),
        ).fetchone()
        if not episode:
            raise ValueError("Episode does not exist.")
        if not episode["script_path"] or episode["status"] != "script_ready":
            raise ValueError("A saved, script-ready episode is required.")
        script_file = Path(episode["script_path"])
        if not script_file.is_file() or script_file.stat().st_size <= 0:
            raise ValueError("The episode script file must exist and be non-empty.")
        if not episode["master_story_reviewed"]:
            raise ValueError("The master story must be human-reviewed first.")
        db.execute(
            """
            UPDATE episodes
            SET human_reviewed=0, autonomous_approved=1,
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (episode_id,),
        )
        _event(
            db,
            episode["story_id"],
            "episode_script_autonomously_approved",
            reason,
            episode_id,
        )
        db.commit()
    return get_episode(db_path, episode_id)


def save_continuity(db_path, story_id, episode_number, continuity):
    if (
        not isinstance(episode_number, int)
        or isinstance(episode_number, bool)
        or episode_number < 1
    ):
        raise ValueError("Episode number must be positive.")

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        story = db.execute(
            "SELECT id FROM stories WHERE id=?",
            (story_id,),
        ).fetchone()

        if not story:
            raise ValueError("Story does not exist.")

        db.execute(
            """
            INSERT INTO story_continuity(
                story_id, episode_number, continuity_json
            )
            VALUES (?, ?, ?)
            ON CONFLICT(story_id, episode_number)
            DO UPDATE SET
                continuity_json=excluded.continuity_json,
                created_at=CURRENT_TIMESTAMP
            """,
            (story_id, episode_number, _json(continuity)),
        )

        _event(
            db,
            story_id,
            "continuity_saved",
            f"Episode {episode_number}",
        )
        db.commit()


def get_continuity(db_path, story_id, episode_number=None):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        if episode_number is None:
            rows = db.execute(
                """
                SELECT * FROM story_continuity
                WHERE story_id=? ORDER BY episode_number
                """,
                (story_id,),
            ).fetchall()
        else:
            rows = db.execute(
                """
                SELECT * FROM story_continuity
                WHERE story_id=? AND episode_number=?
                """,
                (story_id, episode_number),
            ).fetchall()

    return [
        {
            "story_id": row["story_id"],
            "episode_number": row["episode_number"],
            "continuity": json.loads(row["continuity_json"]),
        }
        for row in rows
    ]


def enqueue_episode(db_path, episode_id, provider=""):
    """Queue a human-reviewed, QA-passed episode in strict story order."""
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")

        episode = db.execute(
            """
            SELECT e.*, s.story_code, s.planned_episode_count
            FROM episodes e
            JOIN stories s ON s.id=e.story_id
            WHERE e.id=?
            """,
            (episode_id,),
        ).fetchone()

        if not episode:
            raise ValueError("Episode does not exist.")

        if episode["status"] != "qa_passed" or not episode["human_reviewed"]:
            raise ValueError(
                "Only QA-passed, human-reviewed episodes can be queued."
            )

        registered = db.execute(
            """
            SELECT episode_number, status
            FROM episodes
            WHERE story_id=?
            ORDER BY episode_number
            """,
            (episode["story_id"],),
        ).fetchall()

        expected_numbers = list(
            range(1, episode["planned_episode_count"] + 1)
        )
        actual_numbers = [
            row["episode_number"] for row in registered
        ]

        if actual_numbers != expected_numbers:
            raise ValueError(
                "All planned episodes must be registered in order "
                "before production can begin."
            )

        earlier = [
            row for row in registered
            if row["episode_number"] < episode["episode_number"]
        ]

        if any(row["status"] != "produced" for row in earlier):
            raise ValueError(
                "Earlier episodes must be produced before this episode."
            )

        existing = db.execute(
            "SELECT id FROM production_queue WHERE episode_id=?",
            (episode_id,),
        ).fetchone()

        if existing:
            raise ValueError("Episode is already in the production queue.")

        db.execute(
            """
            INSERT INTO production_queue(episode_id, provider)
            VALUES (?, ?)
            """,
            (episode_id, str(provider).strip()),
        )

        db.execute(
            """
            UPDATE episodes
            SET status='production_queued',
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (episode_id,),
        )

        _event(
            db,
            episode["story_id"],
            "episode_queued_for_production",
            episode["episode_code"],
            episode_id,
        )
        db.commit()

    return get_episode(db_path, episode_id)


def list_production_queue(db_path, story_id=None):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        query = """
            SELECT q.*, e.episode_number, e.episode_code,
                   e.title, e.story_id, s.story_code, s.title AS story_title
            FROM production_queue q
            JOIN episodes e ON e.id=q.episode_id
            JOIN stories s ON s.id=e.story_id
        """
        params = ()

        if story_id is not None:
            query += " WHERE e.story_id=?"
            params = (story_id,)

        query += " ORDER BY s.id, e.episode_number"

        rows = db.execute(query, params).fetchall()

    return [dict(row) for row in rows]


def list_episode_events(db_path, story_id):
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        rows = db.execute(
            """
            SELECT * FROM episode_events
            WHERE story_id=? ORDER BY id
            """,
            (story_id,),
        ).fetchall()

    return [dict(row) for row in rows]


def set_story_documents(
    db_path,
    story_id,
    master_story_path=None,
    series_bible_path=None,
):
    """Save document paths while preserving any path not supplied."""
    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")

        story = db.execute(
            "SELECT * FROM stories WHERE id=?",
            (story_id,),
        ).fetchone()

        if not story:
            raise ValueError("Story does not exist.")

        master_path = (
            story["master_story_path"]
            if master_story_path is None
            else str(master_story_path).strip()
        )
        bible_path = (
            story["series_bible_path"]
            if series_bible_path is None
            else str(series_bible_path).strip()
        )

        if master_story_path is not None and not master_path:
            raise ValueError("Master story path cannot be empty.")

        if series_bible_path is not None and not bible_path:
            raise ValueError("Series bible path cannot be empty.")

        db.execute(
            """
            UPDATE stories
            SET master_story_path=?,
                series_bible_path=?,
                master_story_reviewed=CASE WHEN ?=1 THEN 0 ELSE master_story_reviewed END,
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (master_path, bible_path, 1 if master_story_path is not None else 0, story_id),
        )

        _event(
            db,
            story_id,
            "story_documents_updated",
            f"Master: {master_path}; Bible: {bible_path}",
        )
        db.commit()

    return get_story(db_path, story_id)


def register_episode_plan(
    db_path,
    story_id,
    episodes,
    source_line_count,
):
    """
    Register a complete episode roadmap in one transaction.

    Source ranges must cover lines 1..source_line_count exactly,
    without gaps or overlaps.
    """
    if (
        not isinstance(source_line_count, int)
        or isinstance(source_line_count, bool)
        or source_line_count < 1
    ):
        raise ValueError("Source line count must be a positive integer.")

    if not isinstance(episodes, list) or not episodes:
        raise ValueError("A non-empty episode plan is required.")

    prepared = []

    for expected_number, item in enumerate(episodes, start=1):
        if not isinstance(item, dict):
            raise ValueError("Every episode plan entry must be an object.")

        number = item.get("episode_number")
        start = item.get("source_start_line")
        end = item.get("source_end_line")
        title = str(item.get("title", "")).strip()
        summary = str(item.get("summary", "")).strip()

        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or number != expected_number
        ):
            raise ValueError(
                "Episode numbers must be consecutive, starting at 1."
            )

        if (
            not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
            or start < 1
            or end < start
            or end > source_line_count
        ):
            raise ValueError(
                f"Episode {number} has an invalid source line range."
            )

        if not title:
            raise ValueError(f"Episode {number} requires a title.")

        prepared.append({
            "episode_number": number,
            "title": title,
            "source_start_line": start,
            "source_end_line": end,
            "summary": summary,
        })

    if prepared[0]["source_start_line"] != 1:
        raise ValueError("The first episode must start at source line 1.")

    previous_end = 0

    for item in prepared:
        expected_start = previous_end + 1

        if item["source_start_line"] != expected_start:
            raise ValueError(
                "Episode source ranges must be contiguous with no gaps "
                "or overlaps."
            )

        previous_end = item["source_end_line"]

    if previous_end != source_line_count:
        raise ValueError(
            "The episode plan must cover the complete master story."
        )

    init_series_schema(db_path)

    with closing(connect(db_path)) as db:
        db.execute("BEGIN IMMEDIATE")

        try:
            story = db.execute(
                "SELECT * FROM stories WHERE id=?",
                (story_id,),
            ).fetchone()

            if not story:
                raise ValueError("Story does not exist.")

            if len(prepared) != story["planned_episode_count"]:
                raise ValueError(
                    "Episode plan count does not match the story plan."
                )

            existing_count = db.execute(
                "SELECT COUNT(*) FROM episodes WHERE story_id=?",
                (story_id,),
            ).fetchone()[0]

            if existing_count:
                raise ValueError(
                    "This story already has registered episodes."
                )

            for item in prepared:
                number = item["episode_number"]
                episode_code = (
                    f"{story['story_code']}-E{number:03d}"
                )

                cursor = db.execute(
                    """
                    INSERT INTO episodes(
                        story_id, episode_number, episode_code, title,
                        source_start_line, source_end_line, summary
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        story_id,
                        number,
                        episode_code,
                        item["title"],
                        item["source_start_line"],
                        item["source_end_line"],
                        item["summary"],
                    ),
                )

                _event(
                    db,
                    story_id,
                    "episode_registered",
                    episode_code,
                    cursor.lastrowid,
                )

            _event(
                db,
                story_id,
                "episode_plan_registered",
                f"{len(prepared)} episodes; {source_line_count} source lines",
            )

            db.commit()

        except Exception:
            db.rollback()
            raise

    return list_episodes(db_path, story_id)
