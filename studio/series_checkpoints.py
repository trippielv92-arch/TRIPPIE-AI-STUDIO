"""Persistent, resumable checkpoints for long-form series planning."""

import json
import sqlite3
from contextlib import closing

from .series_manager import init_series_schema


RUN_STATUSES = {
    "planning",
    "bible_saved",
    "batches_in_progress",
    "roadmap_complete",
    "failed",
}


def _connect(db_path):
    conn = sqlite3.connect(str(db_path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def _json(value):
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Checkpoint data must be JSON-serializable.") from exc


def _decode(row):
    """Decode JSON metadata while preserving the bible as plain text."""
    if row is None:
        return None

    result = dict(row)

    for field in ("planning_metadata_json", "generation_json"):
        if field in result:
            raw = result.pop(field)
            result[field.replace("_json", "")] = (
                json.loads(raw) if raw else {}
            )

    if "bible_json" in result:
        result["bible"] = result.pop("bible_json")

    return result


def init_checkpoint_schema(db_path):
    """Create checkpoint tables without modifying existing records."""
    init_series_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS series_planning_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER NOT NULL UNIQUE,
            story_id INTEGER UNIQUE,
            episode_count INTEGER NOT NULL,
            batch_size INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'planning'
                CHECK(status IN (
                    'planning',
                    'bible_saved',
                    'batches_in_progress',
                    'roadmap_complete',
                    'failed'
                )),
            planning_metadata_json TEXT NOT NULL DEFAULT '{}',
            generation_json TEXT NOT NULL DEFAULT '{}',
            bible_json TEXT,
            bible_saved_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE,
            FOREIGN KEY(story_id) REFERENCES stories(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS series_episode_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            batch_number INTEGER NOT NULL,
            first_episode INTEGER NOT NULL,
            last_episode INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN ('pending', 'completed')),
            episodes_json TEXT,
            generation_json TEXT NOT NULL DEFAULT '{}',
            content_hash TEXT NOT NULL DEFAULT '',
            completed_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(run_id, batch_number),
            FOREIGN KEY(run_id)
                REFERENCES series_planning_runs(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_series_batches_run_status
        ON series_episode_batches(run_id, status, batch_number);
        """)
        conn.commit()


def create_or_get_run(
    db_path,
    task_id,
    episode_count,
    batch_size=5,
    planning_metadata=None,
):
    """Create one planning run per task, or return its existing run."""
    if (
        not isinstance(task_id, int)
        or isinstance(task_id, bool)
        or task_id < 1
    ):
        raise ValueError("task_id must be a positive integer.")

    if (
        not isinstance(episode_count, int)
        or isinstance(episode_count, bool)
        or not 1 <= episode_count <= 100
    ):
        raise ValueError("episode_count must be between 1 and 100.")

    if (
        not isinstance(batch_size, int)
        or isinstance(batch_size, bool)
        or not 1 <= batch_size <= 10
    ):
        raise ValueError("batch_size must be between 1 and 10.")

    metadata_json = _json(planning_metadata or {})
    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        existing = conn.execute(
            """
            SELECT *
            FROM series_planning_runs
            WHERE task_id=?
            """,
            (task_id,),
        ).fetchone()

        if existing:
            if (
                existing["episode_count"] != episode_count
                or existing["batch_size"] != batch_size
            ):
                raise ValueError(
                    "Existing planning run has different episode or batch settings."
                )

            conn.commit()
            return _decode(existing)

        cursor = conn.execute(
            """
            INSERT INTO series_planning_runs(
                task_id,
                episode_count,
                batch_size,
                planning_metadata_json
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                task_id,
                episode_count,
                batch_size,
                metadata_json,
            ),
        )

        run_id = cursor.lastrowid

        conn.execute(
            """
            INSERT INTO series_episode_batches(
                run_id,
                batch_number,
                first_episode,
                last_episode
            )
            VALUES (?, 0, 1, ?)
            """,
            (run_id, min(batch_size, episode_count)),
        )

        batch_number = 0
        first_episode = batch_size + 1

        while first_episode <= episode_count:
            last_episode = min(
                first_episode + batch_size - 1,
                episode_count,
            )

            conn.execute(
                """
                INSERT INTO series_episode_batches(
                    run_id,
                    batch_number,
                    first_episode,
                    last_episode
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    run_id,
                    batch_number + 1,
                    first_episode,
                    last_episode,
                ),
            )

            batch_number += 1
            first_episode = last_episode + 1

        conn.commit()

        row = conn.execute(
            "SELECT * FROM series_planning_runs WHERE id=?",
            (run_id,),
        ).fetchone()

    return _decode(row)


def get_run(db_path, run_id):
    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT * FROM series_planning_runs WHERE id=?",
            (run_id,),
        ).fetchone()

    return _decode(row)


def get_run_for_task(db_path, task_id):
    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            """
            SELECT *
            FROM series_planning_runs
            WHERE task_id=?
            """,
            (task_id,),
        ).fetchone()

    return _decode(row)


def attach_story(db_path, run_id, story_id):
    """Attach a story once; retries may only attach the same story."""
    if not isinstance(story_id, int) or isinstance(story_id, bool):
        raise ValueError("story_id must be an integer.")

    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute(
            """
            SELECT story_id
            FROM series_planning_runs
            WHERE id=?
            """,
            (run_id,),
        ).fetchone()

        if row is None:
            raise ValueError("Planning run does not exist.")

        if row["story_id"] not in (None, story_id):
            raise ValueError(
                "Planning run is already attached to a different story."
            )

        conn.execute(
            """
            UPDATE series_planning_runs
            SET story_id=?,
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (story_id, run_id),
        )

        conn.commit()

    return get_run(db_path, run_id)


def save_bible(
    db_path,
    run_id,
    bible,
    generation=None,
):
    """Save a nonempty bible once; identical retries are harmless."""
    if not isinstance(bible, str) or not bible.strip():
        raise ValueError("Series bible must be nonempty text.")

    bible = bible.strip()
    generation_json = _json(generation or {})

    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        row = conn.execute(
            """
            SELECT bible_json
            FROM series_planning_runs
            WHERE id=?
            """,
            (run_id,),
        ).fetchone()

        if row is None:
            raise ValueError("Planning run does not exist.")

        if row["bible_json"] is not None:
            if row["bible_json"] != bible:
                raise ValueError(
                    "A different bible is already saved for this run."
                )
        else:
            conn.execute(
                """
                UPDATE series_planning_runs
                SET bible_json=?,
                    generation_json=?,
                    status='bible_saved',
                    bible_saved_at=CURRENT_TIMESTAMP,
                    updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (bible, generation_json, run_id),
            )

        conn.commit()

    return get_run(db_path, run_id)


def get_batches(db_path, run_id):
    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM series_episode_batches
            WHERE run_id=?
            ORDER BY batch_number
            """,
            (run_id,),
        ).fetchall()

    results = []

    for row in rows:
        item = dict(row)
        item["episodes"] = (
            json.loads(item.pop("episodes_json"))
            if item["episodes_json"]
            else None
        )
        item["generation"] = json.loads(
            item.pop("generation_json")
        )
        results.append(item)

    return results


def save_episode_batch(
    db_path,
    run_id,
    batch_number,
    episodes,
    generation=None,
):
    """Validate batch boundaries and persist a completed batch atomically."""
    if (
        not isinstance(batch_number, int)
        or isinstance(batch_number, bool)
        or batch_number < 0
    ):
        raise ValueError("batch_number must be a nonnegative integer.")

    if not isinstance(episodes, list) or not episodes:
        raise ValueError("Episode batch must be a nonempty list.")

    normalized = []

    for episode in episodes:
        if not isinstance(episode, dict):
            raise ValueError("Every episode must be an object.")

        number = episode.get("number")
        title = episode.get("title")
        summary = episode.get("summary")

        if (
            not isinstance(number, int)
            or isinstance(number, bool)
        ):
            raise ValueError("Episode number must be an integer.")

        if not isinstance(title, str) or not title.strip():
            raise ValueError("Every episode needs a title.")

        if not isinstance(summary, str) or len(summary.strip()) < 40:
            raise ValueError("Every episode needs a substantial summary.")

        normalized.append({
            "number": number,
            "title": title.strip(),
            "summary": summary.strip(),
        })

    episodes_json = _json(normalized)
    generation_json = _json(generation or {})
    content_hash = __import__("hashlib").sha256(
        episodes_json.encode("utf-8")
    ).hexdigest()

    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        batch = conn.execute(
            """
            SELECT *
            FROM series_episode_batches
            WHERE run_id=? AND batch_number=?
            """,
            (run_id, batch_number),
        ).fetchone()

        if batch is None:
            raise ValueError("Episode batch does not exist.")

        expected_numbers = list(
            range(batch["first_episode"], batch["last_episode"] + 1)
        )
        actual_numbers = [item["number"] for item in normalized]

        if actual_numbers != expected_numbers:
            raise ValueError(
                f"Batch must contain episodes {expected_numbers} in order."
            )

        if batch["status"] == "completed":
            if batch["content_hash"] != content_hash:
                raise ValueError(
                    "A different version of this batch is already saved."
                )
        else:
            conn.execute(
                """
                UPDATE series_episode_batches
                SET status='completed',
                    episodes_json=?,
                    generation_json=?,
                    content_hash=?,
                    completed_at=CURRENT_TIMESTAMP,
                    updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (
                    episodes_json,
                    generation_json,
                    content_hash,
                    batch["id"],
                ),
            )

            conn.execute(
                """
                UPDATE series_planning_runs
                SET status='batches_in_progress',
                    updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (run_id,),
            )

        conn.commit()

    return get_batches(db_path, run_id)


def next_pending_batch(db_path, run_id):
    """Return the earliest incomplete batch, or None if all are complete."""
    batches = get_batches(db_path, run_id)

    for batch in batches:
        if batch["status"] != "completed":
            return batch

    return None


def mark_roadmap_complete(db_path, run_id):
    """Only mark complete after the bible and every batch are saved."""
    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        run = conn.execute(
            """
            SELECT episode_count, bible_json
            FROM series_planning_runs
            WHERE id=?
            """,
            (run_id,),
        ).fetchone()

        if run is None:
            raise ValueError("Planning run does not exist.")

        if not run["bible_json"]:
            raise ValueError("Cannot complete roadmap without a saved bible.")

        batches = conn.execute(
            """
            SELECT status, first_episode, last_episode
            FROM series_episode_batches
            WHERE run_id=?
            ORDER BY batch_number
            """,
            (run_id,),
        ).fetchall()

        expected = 1

        for batch in batches:
            if batch["status"] != "completed":
                raise ValueError("Some episode batches are still incomplete.")

            if batch["first_episode"] != expected:
                raise ValueError("Episode batch coverage contains a gap.")

            expected = batch["last_episode"] + 1

        if expected != run["episode_count"] + 1:
            raise ValueError("Episode batches do not cover the full series.")

        conn.execute(
            """
            UPDATE series_planning_runs
            SET status='roadmap_complete',
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (run_id,),
        )

        conn.commit()

    return get_run(db_path, run_id)


def create_story_for_run(
    db_path,
    run_id,
    title,
    category,
    episode_count,
    series_format="episodic",
    target_audience="",
    metadata=None,
):
    """
    Create and attach a story in one transaction.

    A retry for the same planning run returns its existing story instead
    of creating a duplicate.
    """
    from .series_manager import get_story

    title = str(title).strip()
    category = str(category).strip()

    if not title or not category:
        raise ValueError("Story title and category are required.")

    if (
        not isinstance(episode_count, int)
        or isinstance(episode_count, bool)
        or episode_count < 1
    ):
        raise ValueError("Episode count must be a positive integer.")

    metadata_json = _json(metadata or {})

    init_checkpoint_schema(db_path)

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        run = conn.execute(
            """
            SELECT story_id, episode_count
            FROM series_planning_runs
            WHERE id=?
            """,
            (run_id,),
        ).fetchone()

        if run is None:
            raise ValueError("Planning run does not exist.")

        if run["episode_count"] != episode_count:
            raise ValueError(
                "Story episode count does not match its planning run."
            )

        if run["story_id"] is not None:
            story_id = run["story_id"]
            conn.commit()
            return get_story(db_path, story_id)

        cursor = conn.execute(
            """
            INSERT INTO stories(
                title,
                category,
                format,
                target_audience,
                planned_episode_count,
                metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                category,
                str(series_format).strip() or "episodic",
                str(target_audience).strip(),
                episode_count,
                metadata_json,
            ),
        )

        story_id = cursor.lastrowid
        story_code = f"STORY-{story_id:04d}"

        conn.execute(
            "UPDATE stories SET story_code=? WHERE id=?",
            (story_code, story_id),
        )

        conn.execute(
            """
            INSERT INTO episode_events(story_id, event, details)
            VALUES (?, 'story_created', ?)
            """,
            (story_id, story_code),
        )

        conn.execute(
            """
            UPDATE series_planning_runs
            SET story_id=?,
                updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (story_id, run_id),
        )

        conn.commit()

    story = get_story(db_path, story_id)

    if story is None:
        raise RuntimeError("Created story could not be retrieved.")

    return story
