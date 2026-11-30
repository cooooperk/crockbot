"""SQLite roster: bots, chats, memory, and skills."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.config import SHAPES

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS bots (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  shape TEXT NOT NULL,
  color TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  is_primary INTEGER NOT NULL DEFAULT 0,
  is_worker INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chats (
  id TEXT PRIMARY KEY,
  bot_id TEXT NOT NULL REFERENCES bots(id),
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  pending_json TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  trace_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  bot_id TEXT NOT NULL REFERENCES bots(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS skills (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  body TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS routines (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  bot_id TEXT NOT NULL,
  prompt TEXT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'auto',
  hour INTEGER NOT NULL,
  minute INTEGER NOT NULL,
  days TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  next_at TEXT NOT NULL,
  last_at TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS queue (
  id TEXT PRIMARY KEY,
  routine_id TEXT NOT NULL DEFAULT '',
  bot_id TEXT NOT NULL,
  prompt TEXT NOT NULL,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  chat_id TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  started_at TEXT NOT NULL DEFAULT '',
  finished_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_chats_updated ON chats(updated_at);
CREATE INDEX IF NOT EXISTS idx_queue_status ON queue(status, created_at);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id, created_at);
CREATE INDEX IF NOT EXISTS idx_memories_bot ON memories(bot_id, created_at);
"""

LOG_CAP = 40


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


def title_from(text: str) -> str:
    line = " ".join(text.strip().split())
    if not line:
        return "New chat"
    if len(line) > 42:
        return line[:41].rstrip() + "…"
    return line


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _conn(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def init(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            _ensure_column(conn, "chats", "pending_json", "TEXT NOT NULL DEFAULT ''")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                "INSERT OR IGNORE INTO profile(key, value) VALUES ('name', ''), ('timezone', '')"
            )
            count = conn.execute("SELECT COUNT(*) AS n FROM bots").fetchone()["n"]
            if count == 0:
                created = now_iso()
                conn.executemany(
                    """
                    INSERT INTO bots (id, name, shape, color, label, is_primary, is_worker, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        ("crock", "Crock", "circle", "#ece7dc", "Primary", 1, 0, created),
                        ("worker", "Worker", "hex", "#7c9cff", "Writes the answers", 0, 1, created),
                    ],
                )

    def profile(self) -> dict:
        with self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM profile").fetchall()
        data = {row["key"]: row["value"] for row in rows}
        return {"name": data.get("name", ""), "timezone": data.get("timezone", "")}

    def set_profile(self, name: str | None = None, timezone_name: str | None = None) -> dict:
        with self._conn() as conn:
            if name is not None:
                conn.execute("UPDATE profile SET value = ? WHERE key = 'name'", (name.strip(),))
            if timezone_name is not None:
                conn.execute(
                    "UPDATE profile SET value = ? WHERE key = 'timezone'",
                    (timezone_name.strip(),),
                )
        return self.profile()

    def bots(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM bots
                ORDER BY is_primary DESC, is_worker DESC, name COLLATE NOCASE
                """
            ).fetchall()
        return [_bot(row) for row in rows]

    def bot(self, bot_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM bots WHERE id = ?", (bot_id,)).fetchone()
        return _bot(row) if row else None

    def create_bot(self, name: str, shape: str, color: str) -> dict:
        if shape not in SHAPES:
            raise ValueError("unknown shape")
        bot_id = new_id()
        created = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO bots (id, name, shape, color, label, is_primary, is_worker, created_at)
                VALUES (?, ?, ?, ?, '', 0, 0, ?)
                """,
                (bot_id, name.strip(), shape, color, created),
            )
        return self.bot(bot_id)

    def update_bot(
        self,
        bot_id: str,
        *,
        name: str | None = None,
        label: str | None = None,
        shape: str | None = None,
        color: str | None = None,
    ) -> dict | None:
        current = self.bot(bot_id)
        if current is None:
            return None
        if current["isPrimary"] or current["isWorker"]:
            shape = None
            color = None
        if shape is not None and shape not in SHAPES:
            raise ValueError("unknown shape")
        updates = {
            "name": current["name"] if name is None else name.strip(),
            "label": current["label"] if label is None else label.strip(),
            "shape": current["shape"] if shape is None else shape,
            "color": current["color"] if color is None else color,
        }
        if not updates["name"]:
            raise ValueError("name required")
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE bots SET name = ?, label = ?, shape = ?, color = ? WHERE id = ?
                """,
                (updates["name"], updates["label"], updates["shape"], updates["color"], bot_id),
            )
        return self.bot(bot_id)

    def apply_hardware_look(self, crock: dict, worker: dict) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE bots SET shape = ?, color = ? WHERE is_primary = 1",
                (crock["shape"], crock["color"]),
            )
            conn.execute(
                "UPDATE bots SET shape = ?, color = ? WHERE is_worker = 1",
                (worker["shape"], worker["color"]),
            )

    def set_pending(self, chat_id: str, pending: dict | None) -> None:
        if pending and pending.get("goals"):
            payload = json.dumps(
                {
                    "status": "confirm",
                    "goals": [str(item)[:180] for item in pending["goals"][:8]],
                    "request": str(pending.get("request") or "")[:2000],
                }
            )
        else:
            payload = ""
        with self._conn() as conn:
            conn.execute(
                "UPDATE chats SET pending_json = ? WHERE id = ?",
                (payload, chat_id),
            )

    def memories(self, bot_id: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM memories WHERE bot_id = ?
                ORDER BY created_at ASC
                """,
                (bot_id,),
            ).fetchall()
        return [_memory(row) for row in rows]

    def add_memory(self, bot_id: str, kind: str, text: str) -> dict:
        memory_id = new_id()
        created = now_iso()
        cleaned = " ".join(text.strip().split())
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO memories (id, bot_id, kind, text, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (memory_id, bot_id, kind, cleaned, created),
            )
            if kind == "log":
                extra = conn.execute(
                    """
                    SELECT id FROM memories
                    WHERE bot_id = ? AND kind = 'log'
                    ORDER BY created_at DESC
                    LIMIT -1 OFFSET ?
                    """,
                    (bot_id, LOG_CAP),
                ).fetchall()
                for row in extra:
                    conn.execute("DELETE FROM memories WHERE id = ?", (row["id"],))
        return {
            "id": memory_id,
            "botId": bot_id,
            "kind": kind,
            "text": cleaned,
            "createdAt": created,
        }

    def delete_memory(self, memory_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cur.rowcount > 0

    def forget_phrase(self, bot_id: str, phrase: str) -> list[str]:
        needle = phrase.strip().lower()
        if len(needle) < 3:
            return []
        removed: list[str] = []
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, text FROM memories WHERE bot_id = ?",
                (bot_id,),
            ).fetchall()
            for row in rows:
                hay = row["text"].lower()
                if needle in hay or hay in needle:
                    conn.execute("DELETE FROM memories WHERE id = ?", (row["id"],))
                    removed.append(row["text"])
            skills = conn.execute("SELECT id, name FROM skills").fetchall()
            for row in skills:
                if needle in row["name"].lower() or row["name"].lower() in needle:
                    conn.execute("DELETE FROM skills WHERE id = ?", (row["id"],))
                    removed.append(f"skill {row['name']}")
        return removed

    def skills(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM skills ORDER BY name COLLATE NOCASE").fetchall()
        return [_skill(row) for row in rows]

    def save_skill(self, name: str, body: str) -> dict:
        cleaned = " ".join(name.strip().strip("\"'").split())
        text = body.strip()
        if not cleaned or not text:
            raise ValueError("skill needs a name and a body")
        created = now_iso()
        with self._conn() as conn:
            existing = conn.execute(
                "SELECT id FROM skills WHERE name = ? COLLATE NOCASE",
                (cleaned,),
            ).fetchone()
            if existing:
                conn.execute(
                    "UPDATE skills SET body = ?, created_at = ? WHERE id = ?",
                    (text, created, existing["id"]),
                )
                skill_id = existing["id"]
            else:
                skill_id = new_id()
                conn.execute(
                    "INSERT INTO skills (id, name, body, created_at) VALUES (?, ?, ?, ?)",
                    (skill_id, cleaned, text, created),
                )
        return {"id": skill_id, "name": cleaned, "body": text, "createdAt": created}

    def delete_skill(self, skill_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM skills WHERE id = ?", (skill_id,))
        return cur.rowcount > 0

    def skills_named_in(self, text: str) -> list[dict]:
        folded = text.lower()
        matched = []
        for skill in self.skills():
            name = skill["name"].strip()
            if len(name) >= 3 and name.lower() in folded:
                matched.append(skill)
        return matched[:2]

    def chats(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM chats ORDER BY updated_at DESC"
            ).fetchall()
        return [_chat(row) for row in rows]

    def chat(self, chat_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return _chat(row) if row else None

    def create_chat(self, bot_id: str, title: str) -> dict:
        chat_id = new_id()
        created = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO chats (id, bot_id, title, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chat_id, bot_id, title, created, created),
            )
        return self.chat(chat_id)

    def touch_chat(self, chat_id: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?",
                (now_iso(), chat_id),
            )

    def delete_chat(self, chat_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        return cur.rowcount > 0

    def messages(self, chat_id: str) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM messages WHERE chat_id = ?
                ORDER BY created_at ASC, rowid ASC
                """,
                (chat_id,),
            ).fetchall()
        return [_message(row) for row in rows]

    def add_message(self, chat_id: str, role: str, content: str, trace: dict | None = None) -> dict:
        message_id = new_id()
        created = now_iso()
        payload = json.dumps(trace or {"steps": [], "seconds": 0})
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO messages (id, chat_id, role, content, trace_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (message_id, chat_id, role, content, payload, created),
            )
            conn.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?",
                (created, chat_id),
            )
        return {
            "id": message_id,
            "chatId": chat_id,
            "role": role,
            "content": content,
            "trace": trace or {"steps": [], "seconds": 0},
            "createdAt": created,
        }

    def delete_message(self, message_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
        return cur.rowcount > 0

    def routines(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM routines ORDER BY hour, minute, name COLLATE NOCASE").fetchall()
        return [_routine(row) for row in rows]

    def save_routine(self, *, name, bot_id, prompt, hour, minute, days, next_at, mode="auto") -> dict:
        routine_id = new_id()
        created = now_iso()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO routines (
                  id, name, bot_id, prompt, mode, hour, minute, days, enabled, next_at, last_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, '', ?)
                """,
                (routine_id, name, bot_id, prompt, mode, hour, minute, days, next_at, created),
            )
        return self.routine(routine_id)

    def routine(self, routine_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
        return _routine(row) if row else None

    def delete_routine(self, routine_id: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
            conn.execute("DELETE FROM queue WHERE routine_id = ? AND status = 'queued'", (routine_id,))
        return cur.rowcount > 0

    def enqueue_due(self, now_iso_value: str, following) -> int:
        added = 0
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM routines
                WHERE enabled = 1 AND next_at <= ?
                ORDER BY next_at ASC
                """,
                (now_iso_value,),
            ).fetchall()
            for row in rows:
                created = now_iso()
                conn.execute(
                    """
                    INSERT INTO queue (
                      id, routine_id, bot_id, prompt, mode, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'queued', ?)
                    """,
                    (new_id(), row["id"], row["bot_id"], row["prompt"], row["mode"], created),
                )
                conn.execute(
                    "UPDATE routines SET next_at = ? WHERE id = ?",
                    (following(row), row["id"]),
                )
                added += 1
        return added

    def release_stuck(self) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE queue SET status = 'queued', started_at = '' WHERE status = 'running'")

    def claim_queue(self) -> dict | None:
        with self._conn() as conn:
            running = conn.execute("SELECT COUNT(*) AS n FROM queue WHERE status = 'running'").fetchone()["n"]
            if running:
                return None
            row = conn.execute(
                "SELECT * FROM queue WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            started = now_iso()
            conn.execute(
                "UPDATE queue SET status = 'running', started_at = ? WHERE id = ?",
                (started, row["id"]),
            )
        return self.queue_item(row["id"])

    def finish_queue(self, item_id: str, *, chat_id: str = "", error: str = "") -> None:
        status = "error" if error else "done"
        finished = now_iso()
        with self._conn() as conn:
            row = conn.execute("SELECT routine_id FROM queue WHERE id = ?", (item_id,)).fetchone()
            conn.execute(
                """
                UPDATE queue
                SET status = ?, chat_id = ?, error = ?, finished_at = ?
                WHERE id = ?
                """,
                (status, chat_id, error[:300], finished, item_id),
            )
            if row and row["routine_id"] and not error:
                conn.execute(
                    "UPDATE routines SET last_at = ? WHERE id = ?",
                    (finished, row["routine_id"]),
                )

    def queue_item(self, item_id: str) -> dict | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM queue WHERE id = ?", (item_id,)).fetchone()
        return _queue(row) if row else None

    def queue_items(self, limit: int = 12) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM queue ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_queue(row) for row in rows]


def _routine(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "botId": row["bot_id"],
        "prompt": row["prompt"],
        "mode": row["mode"],
        "hour": row["hour"],
        "minute": row["minute"],
        "days": row["days"],
        "enabled": bool(row["enabled"]),
        "nextAt": row["next_at"],
        "lastAt": row["last_at"],
    }


def _queue(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "routineId": row["routine_id"],
        "botId": row["bot_id"],
        "prompt": row["prompt"],
        "mode": row["mode"],
        "status": row["status"],
        "chatId": row["chat_id"],
        "error": row["error"],
        "createdAt": row["created_at"],
    }


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    if any(row["name"] == column for row in rows):
        return
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _bot(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "shape": row["shape"],
        "color": row["color"],
        "label": row["label"],
        "isPrimary": bool(row["is_primary"]),
        "isWorker": bool(row["is_worker"]),
    }


def _memory(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "botId": row["bot_id"],
        "kind": row["kind"],
        "text": row["text"],
        "createdAt": row["created_at"],
    }


def _skill(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "body": row["body"],
        "createdAt": row["created_at"],
    }


def _chat(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "botId": row["bot_id"],
        "title": row["title"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "pending": _pending(row["pending_json"] if "pending_json" in row.keys() else ""),
    }


def _pending(raw: str) -> dict | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    goals = []
    for item in data.get("goals") or []:
        text = str(item).strip()
        if text:
            goals.append(text[:180])
        if len(goals) >= 8:
            break
    if not goals:
        return None
    return {
        "status": "confirm",
        "goals": goals,
        "request": str(data.get("request") or "")[:2000],
    }


def _message(row: sqlite3.Row) -> dict:
    try:
        trace = json.loads(row["trace_json"] or "{}")
    except json.JSONDecodeError:
        trace = {"steps": [], "seconds": 0}
    if isinstance(trace, list):
        trace = {"steps": trace, "seconds": 0}
    return {
        "id": row["id"],
        "chatId": row["chat_id"],
        "role": row["role"],
        "content": row["content"],
        "trace": trace,
        "createdAt": row["created_at"],
    }
