"""聊天表结构、旧库迁移和消息写入。"""

import json
import sqlite3
import time
from pathlib import Path

from aurora.vision import decode_image


def connect(database: Path) -> sqlite3.Connection:
    db = sqlite3.connect(database)
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(db: sqlite3.Connection) -> None:
    """在同一事务内创建表并转换旧历史。"""
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, "
            "title TEXT, pinned_at REAL, created_at INTEGER)"
        )
        columns = {column[1] for column in db.execute("PRAGMA table_info(sessions)")}
        for name, data_type in (("title", "TEXT"), ("pinned_at", "REAL"), ("created_at", "INTEGER")):
            if name not in columns:
                db.execute(f"ALTER TABLE sessions ADD COLUMN {name} {data_type}")
        db.execute("CREATE INDEX IF NOT EXISTS sessions_owner_idx ON sessions(owner_id)")
        db.execute(
            "CREATE TABLE IF NOT EXISTS attachments ("
            "id TEXT NOT NULL, session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, "
            "mime_type TEXT NOT NULL, data BLOB NOT NULL, size_bytes INTEGER NOT NULL, "
            "created_at INTEGER, PRIMARY KEY (session_id, id))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS messages ("
            "session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE, seq INTEGER NOT NULL, "
            "role TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL, attachment_id TEXT, "
            "display_content TEXT, confirmed INTEGER, created_at INTEGER, PRIMARY KEY (session_id, seq), "
            "FOREIGN KEY (session_id, attachment_id) REFERENCES attachments(session_id, id))"
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS messages_attachment_idx "
            "ON messages(session_id, attachment_id, kind)"
        )
        if "history" in columns:
            for session_id, raw in db.execute("SELECT id, history FROM sessions"):
                history = json.loads(raw)
                for turn in history:
                    if turn.get("kind") == "image":
                        mime, data = decode_image(turn["image"])
                        store_image(db, session_id, turn["image_id"], mime, data, None)
                append_messages(db, session_id, history, None)
            db.execute("ALTER TABLE sessions DROP COLUMN history")


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def store_image(db: sqlite3.Connection, session_id: str, image_id: str,
                mime: str, data: bytes, created_at: int | None) -> None:
    db.execute(
        "INSERT INTO attachments (id, session_id, mime_type, data, size_bytes, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (image_id, session_id, mime, data, len(data), created_at),
    )


def append_messages(db: sqlite3.Connection, session_id: str,
                    turns: list[dict], created_at: int | None) -> None:
    start = db.execute(
        "SELECT COALESCE(MAX(seq), 0) FROM messages WHERE session_id = ?", (session_id,),
    ).fetchone()[0]
    db.executemany(
        "INSERT INTO messages (session_id, seq, role, kind, content, attachment_id, "
        "display_content, confirmed, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(session_id, seq, turn["role"], turn.get("kind", "text"), turn["content"],
          turn.get("image_id"), turn.get("display_content"), turn.get("confirmed"), created_at)
         for seq, turn in enumerate(turns, start + 1)],
    )
