"""Database-backed task engine for TRIPPIE_AI_STUDIO."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


TASK_STATUSES = {
    "pending",
    "in_progress",
    "completed",
    "failed",
    "cancelled",
}


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value=None):
    value = value or utc_now()
    return value.isoformat(timespec="seconds")


def _connect(db_path):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_task_schema(db_path):
    """Create task tables and indexes without touching existing records."""
    conn = sqlite3.connect(str(db_path), timeout=10)

    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 10000")

        conn.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_type TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK(status IN (
                    'pending', 'in_progress', 'completed',
                    'failed', 'cancelled'
                )),
            priority INTEGER NOT NULL DEFAULT 50,
            assigned_agent_id INTEGER,
            created_by TEXT NOT NULL DEFAULT 'studio',
            retry_count INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 2,
            error TEXT NOT NULL DEFAULT '',
            lease_until TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT,
            completed_at TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(assigned_agent_id)
                REFERENCES agents(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_tasks_status_priority
        ON tasks(status, priority DESC, created_at);

        CREATE INDEX IF NOT EXISTS idx_tasks_agent_status
        ON tasks(assigned_agent_id, status);

        CREATE TABLE IF NOT EXISTS agent_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            agent_id INTEGER,
            task_id INTEGER,
            event TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(agent_id)
                REFERENCES agents(id) ON DELETE SET NULL,
            FOREIGN KEY(task_id)
                REFERENCES tasks(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_agent_logs_agent
        ON agent_logs(agent_id, created_at);

        CREATE TABLE IF NOT EXISTS artifacts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER,
            agent_id INTEGER,
            artifact_type TEXT NOT NULL,
            name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(task_id)
                REFERENCES tasks(id) ON DELETE SET NULL,
            FOREIGN KEY(agent_id)
                REFERENCES agents(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS agent_heartbeats (
            agent_id INTEGER PRIMARY KEY,
            last_seen TEXT NOT NULL,
            state TEXT NOT NULL DEFAULT 'idle',
            details TEXT NOT NULL DEFAULT '',
            FOREIGN KEY(agent_id)
                REFERENCES agents(id) ON DELETE CASCADE
        );
        """)

        conn.commit()
    finally:
        conn.close()


def _json(value):
    try:
        return json.dumps(value if value is not None else {}, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("Task data must be JSON-serializable.") from exc


def _log(conn, agent_id, task_id, event, details=""):
    conn.execute(
        """
        INSERT INTO agent_logs(agent_id, task_id, event, details)
        VALUES (?, ?, ?, ?)
        """,
        (agent_id, task_id, event, details),
    )


def create_task(
    db_path,
    task_type,
    title,
    description="",
    payload=None,
    assigned_agent_id=None,
    priority=50,
    max_retries=2,
    created_by="studio",
):
    task_type = str(task_type).strip()
    title = str(title).strip()

    if not task_type or len(task_type) > 100:
        raise ValueError("Task type must contain 1–100 characters.")

    if not title or len(title) > 200:
        raise ValueError("Task title must contain 1–200 characters.")

    if not isinstance(priority, int) or not 1 <= priority <= 100:
        raise ValueError("Priority must be an integer between 1 and 100.")

    if not isinstance(max_retries, int) or not 0 <= max_retries <= 10:
        raise ValueError("max_retries must be between 0 and 10.")

    payload_json = _json(payload)

    with closing(_connect(db_path)) as conn:
        if assigned_agent_id is not None:
            agent = conn.execute(
                "SELECT id FROM agents WHERE id=?",
                (assigned_agent_id,),
            ).fetchone()

            if not agent:
                raise ValueError("The assigned agent does not exist.")

        cursor = conn.execute(
            """
            INSERT INTO tasks(
                task_type, title, description, payload_json,
                assigned_agent_id, priority, max_retries, created_by
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_type,
                title,
                description,
                payload_json,
                assigned_agent_id,
                priority,
                max_retries,
                created_by,
            ),
        )

        task_id = cursor.lastrowid

        _log(
            conn,
            assigned_agent_id,
            task_id,
            "task_created",
            title,
        )

        conn.commit()
        return task_id


def get_task(db_path, task_id):
    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            "SELECT * FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()

    if not row:
        return None

    task = dict(row)
    task["payload"] = json.loads(task.pop("payload_json"))
    task["result"] = json.loads(task.pop("result_json"))
    return task


def list_tasks(db_path, status=None, limit=100):
    if not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("Limit must be between 1 and 500.")

    with closing(_connect(db_path)) as conn:
        if status is not None:
            if status not in TASK_STATUSES:
                raise ValueError("Invalid task status.")

            rows = conn.execute(
                """
                SELECT * FROM tasks
                WHERE status=?
                ORDER BY priority DESC, id ASC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM tasks
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    results = []

    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        item["result"] = json.loads(item.pop("result_json"))
        results.append(item)

    return results


def claim_task(
    db_path,
    agent_id,
    lease_seconds=300,
    allowed_task_types=None,
    task_id=None,
):
    """
    Atomically claim a pending task or recover this agent's expired lease.

    Expired tasks retain their task ID, payload, retry count and checkpoints.
    A different agent cannot steal a task assigned to another agent.
    """
    if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool):
        raise ValueError("Lease must be an integer.")
    if not 30 <= lease_seconds <= 3600:
        raise ValueError("Lease must be between 30 and 3600 seconds.")

    if task_id is not None and (
        not isinstance(task_id, int) or isinstance(task_id, bool) or task_id < 1
    ):
        raise ValueError("task_id must be a positive integer.")

    if allowed_task_types is not None:
        allowed_task_types = list(dict.fromkeys(allowed_task_types))
        if any(
            not isinstance(item, str) or not item.strip()
            for item in allowed_task_types
        ):
            raise ValueError("Invalid allowed task types.")
        if not allowed_task_types:
            return None

    conn = _connect(db_path)

    try:
        conn.execute("BEGIN IMMEDIATE")

        agent = conn.execute(
            "SELECT id, name, status FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone()

        if not agent:
            raise ValueError("Agent does not exist.")
        if agent["status"] != "active":
            raise ValueError("Paused agents cannot claim tasks.")

        now = utc_now()
        now_text = timestamp(now)
        lease_until = timestamp(now + timedelta(seconds=lease_seconds))

        conditions = """
            status='pending'
            OR (
                status='in_progress'
                AND lease_until IS NOT NULL
                AND lease_until <= ?
            )
        """

        params = [now_text, agent_id]

        query = f"""
            SELECT * FROM tasks
            WHERE ({conditions})
              AND (assigned_agent_id IS NULL OR assigned_agent_id=?)
        """

        if allowed_task_types is not None:
            placeholders = ",".join("?" for _ in allowed_task_types)
            query += f" AND task_type IN ({placeholders})"
            params.extend(allowed_task_types)

        if task_id is not None:
            query += " AND id=?"
            params.append(task_id)

        query += " ORDER BY priority DESC, id ASC LIMIT 1"

        task = conn.execute(query, params).fetchone()

        if not task:
            conn.commit()
            return None

        was_expired = task["status"] == "in_progress"

        if was_expired:
            cursor = conn.execute(
                """
                UPDATE tasks
                SET assigned_agent_id=?,
                    lease_until=?,
                    updated_at=?
                WHERE id=?
                  AND status='in_progress'
                  AND lease_until IS NOT NULL
                  AND lease_until <= ?
                """,
                (agent_id, lease_until, now_text, task["id"], now_text),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE tasks
                SET status='in_progress',
                    assigned_agent_id=?,
                    started_at=COALESCE(started_at, ?),
                    lease_until=?,
                    updated_at=?
                WHERE id=? AND status='pending'
                """,
                (agent_id, now_text, lease_until, now_text, task["id"]),
            )

        if cursor.rowcount != 1:
            raise RuntimeError("Task claim changed unexpectedly; retry safely.")

        event = "task_lease_reclaimed" if was_expired else "task_claimed"
        details = (
            f"{agent['name']} recovered expired task #{task['id']}."
            if was_expired
            else agent["name"]
        )

        _log(conn, agent_id, task["id"], event, details)

        conn.execute(
            """
            INSERT INTO agent_heartbeats(agent_id, last_seen, state, details)
            VALUES (?, ?, 'working', ?)
            ON CONFLICT(agent_id) DO UPDATE SET
                last_seen=excluded.last_seen,
                state='working',
                details=excluded.details
            """,
            (agent_id, now_text, f"Working on task #{task['id']}"),
        )

        conn.commit()
        return get_task(db_path, task["id"])

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def renew_task_lease(db_path, task_id, agent_id, lease_seconds=300):
    """
    Extend an active task lease.

    An already expired lease cannot be renewed: it must be reclaimed through
    claim_task so two workers cannot silently continue the same task.
    """
    if not isinstance(lease_seconds, int) or isinstance(lease_seconds, bool):
        raise ValueError("Lease must be an integer.")
    if not 30 <= lease_seconds <= 3600:
        raise ValueError("Lease must be between 30 and 3600 seconds.")

    now = utc_now()
    now_text = timestamp(now)
    new_lease = timestamp(now + timedelta(seconds=lease_seconds))

    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")

        cursor = conn.execute(
            """
            UPDATE tasks
            SET lease_until=?, updated_at=?
            WHERE id=?
              AND assigned_agent_id=?
              AND status='in_progress'
              AND lease_until IS NOT NULL
              AND lease_until > ?
            """,
            (new_lease, now_text, task_id, agent_id, now_text),
        )

        if cursor.rowcount != 1:
            conn.rollback()
            raise ValueError(
                "Cannot renew this task: it is not actively leased to this agent."
            )

        conn.execute(
            """
            UPDATE agent_heartbeats
            SET last_seen=?, state='working', details=?
            WHERE agent_id=?
            """,
            (now_text, f"Renewed lease for task #{task_id}", agent_id),
        )

        conn.commit()

    return get_task(db_path, task_id)

def complete_task(db_path, task_id, agent_id, result=None):
    result_json = _json(result)

    with closing(_connect(db_path)) as conn:
        task = conn.execute(
            "SELECT * FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()

        if not task:
            raise ValueError("Task does not exist.")

        if task["status"] != "in_progress":
            raise ValueError("Only an in-progress task can be completed.")

        if task["assigned_agent_id"] != agent_id:
            raise ValueError("This task is assigned to another agent.")

        now = timestamp()

        conn.execute(
            """
            UPDATE tasks
            SET status='completed',
                result_json=?,
                error='',
                lease_until=NULL,
                completed_at=?,
                updated_at=?
            WHERE id=?
            """,
            (result_json, now, now, task_id),
        )

        _log(conn, agent_id, task_id, "task_completed", "Task completed successfully.")

        conn.execute(
            """
            UPDATE agent_heartbeats
            SET last_seen=?, state='idle', details=?
            WHERE agent_id=?
            """,
            (now, f"Completed task #{task_id}", agent_id),
        )

        conn.commit()

    return get_task(db_path, task_id)


def fail_task(db_path, task_id, agent_id, error, retryable=True):
    error = str(error).strip() or "Unspecified task failure."

    with closing(_connect(db_path)) as conn:
        task = conn.execute(
            "SELECT * FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()

        if not task:
            raise ValueError("Task does not exist.")

        if task["status"] != "in_progress":
            raise ValueError("Only an in-progress task can fail.")

        if task["assigned_agent_id"] != agent_id:
            raise ValueError("This task is assigned to another agent.")

        retry_count = task["retry_count"] + 1
        can_retry = retryable and retry_count <= task["max_retries"]
        new_status = "pending" if can_retry else "failed"
        now = timestamp()

        conn.execute(
            """
            UPDATE tasks
            SET status=?,
                retry_count=?,
                error=?,
                lease_until=NULL,
                updated_at=?,
                completed_at=CASE WHEN ?='failed' THEN ? ELSE NULL END
            WHERE id=?
            """,
            (new_status, retry_count, error, now, new_status, now, task_id),
        )

        _log(
            conn,
            agent_id,
            task_id,
            "task_retry_scheduled" if can_retry else "task_failed",
            error,
        )

        conn.execute(
            """
            UPDATE agent_heartbeats
            SET last_seen=?, state='idle', details=?
            WHERE agent_id=?
            """,
            (now, f"Task #{task_id}: {new_status}", agent_id),
        )

        conn.commit()

    return get_task(db_path, task_id)


def cancel_task(db_path, task_id):
    with closing(_connect(db_path)) as conn:
        task = conn.execute(
            "SELECT * FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone()

        if not task:
            raise ValueError("Task does not exist.")

        if task["status"] not in {"pending", "in_progress"}:
            raise ValueError("Only pending or in-progress tasks can be cancelled.")

        conn.execute(
            """
            UPDATE tasks
            SET status='cancelled',
                lease_until=NULL,
                updated_at=?
            WHERE id=?
            """,
            (timestamp(), task_id),
        )

        _log(
            conn,
            task["assigned_agent_id"],
            task_id,
            "task_cancelled",
            "Cancelled by studio owner.",
        )

        conn.commit()

    return get_task(db_path, task_id)


def heartbeat(db_path, agent_id, state="idle", details=""):
    if state not in {"idle", "working", "paused", "error"}:
        raise ValueError("Invalid heartbeat state.")

    now = timestamp()

    with closing(_connect(db_path)) as conn:
        agent = conn.execute(
            "SELECT id FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone()

        if not agent:
            raise ValueError("Agent does not exist.")

        conn.execute(
            """
            INSERT INTO agent_heartbeats(agent_id, last_seen, state, details)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(agent_id) DO UPDATE SET
                last_seen=excluded.last_seen,
                state=excluded.state,
                details=excluded.details
            """,
            (agent_id, now, state, details),
        )

        conn.commit()

    return now


def log_agent_activity(db_path, agent_id, event, details="", task_id=None):
    with closing(_connect(db_path)) as conn:
        if not conn.execute(
            "SELECT id FROM agents WHERE id=?",
            (agent_id,),
        ).fetchone():
            raise ValueError("Agent does not exist.")

        if task_id is not None and not conn.execute(
            "SELECT id FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone():
            raise ValueError("Task does not exist.")

        _log(conn, agent_id, task_id, event, details)
        conn.commit()


def add_artifact(
    db_path,
    artifact_type,
    name,
    file_path,
    task_id=None,
    agent_id=None,
    metadata=None,
):
    artifact_type = str(artifact_type).strip()
    name = str(name).strip()
    file_path = str(file_path).strip()

    if not artifact_type or not name or not file_path:
        raise ValueError("Artifact type, name and file path are required.")

    metadata_json = _json(metadata)

    with closing(_connect(db_path)) as conn:
        cursor = conn.execute(
            """
            INSERT INTO artifacts(
                task_id, agent_id, artifact_type, name,
                file_path, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                task_id,
                agent_id,
                artifact_type,
                name,
                file_path,
                metadata_json,
            ),
        )

        artifact_id = cursor.lastrowid
        conn.commit()

    return artifact_id
