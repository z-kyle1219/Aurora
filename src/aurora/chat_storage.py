"""聊天表结构、旧库迁移和消息写入。"""

import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from aurora.vision import decode_image


def connect(database: Path) -> sqlite3.Connection:
    db = sqlite3.connect(database)
    db.execute("PRAGMA foreign_keys = ON")
    return db


@contextmanager
def _schema_transaction(db: sqlite3.Connection):
    # Rebuilding sessions must leave its child rows in place.
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise sqlite3.IntegrityError("聊天数据库存在无法关联的记录，迁移已回滚")
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def initialize(db: sqlite3.Connection, development_owner: str | None) -> None:
    """在同一事务内创建表并转换旧历史。"""
    with _schema_transaction(db):
        db.execute(
            "CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, nickname TEXT NOT NULL UNIQUE, "
            "salt BLOB NOT NULL, password_hash BLOB NOT NULL, deleted_at INTEGER, "
            "internal INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS logins (token_hash TEXT PRIMARY KEY, "
            "account_id TEXT NOT NULL REFERENCES accounts(id), expires_at INTEGER NOT NULL, deleted_at INTEGER)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES accounts(id), "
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
        for table in ("accounts", "logins", "sessions", "messages", "attachments"):
            table_columns = {column[1] for column in db.execute(f"PRAGMA table_info({table})")}
            if "deleted_at" not in table_columns:
                db.execute(f"ALTER TABLE {table} ADD COLUMN deleted_at INTEGER")
            if table == "accounts" and "internal" not in table_columns:
                db.execute("ALTER TABLE accounts ADD COLUMN internal INTEGER NOT NULL DEFAULT 0")
        for owner in {"dev-user", development_owner} - {None}:
            if owner == development_owner or db.execute(
                "SELECT 1 FROM sessions WHERE owner_id = ? LIMIT 1", (owner,),
            ).fetchone():
                db.execute(
                    "INSERT INTO accounts (id, nickname, salt, password_hash, internal) "
                    "VALUES (?, ?, ?, ?, 1) ON CONFLICT(id) DO NOTHING",
                    (owner, "internal:" + secrets.token_hex(16), secrets.token_bytes(16), secrets.token_bytes(64)),
                )
        if not db.execute("PRAGMA foreign_key_list(sessions)").fetchone():
            db.execute(
                "CREATE TABLE sessions_new (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES accounts(id), "
                "title TEXT, pinned_at REAL, created_at INTEGER, deleted_at INTEGER)"
            )
            db.execute(
                "INSERT INTO sessions_new (rowid, id, owner_id, title, pinned_at, created_at, deleted_at) "
                "SELECT rowid, id, owner_id, title, pinned_at, created_at, deleted_at FROM sessions"
            )
            db.execute("DROP TABLE sessions")
            db.execute("ALTER TABLE sessions_new RENAME TO sessions")
            db.execute("CREATE INDEX sessions_owner_idx ON sessions(owner_id)")
        if not db.execute("PRAGMA foreign_key_list(logins)").fetchone():
            db.execute(
                "CREATE TABLE logins_new (token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL "
                "REFERENCES accounts(id), expires_at INTEGER NOT NULL, deleted_at INTEGER)"
            )
            db.execute("INSERT INTO logins_new SELECT token_hash, account_id, expires_at, deleted_at FROM logins")
            db.execute("DROP TABLE logins")
            db.execute("ALTER TABLE logins_new RENAME TO logins")
        db.execute("CREATE INDEX IF NOT EXISTS logins_account_idx ON logins(account_id)")
        db.execute(
            "CREATE TRIGGER IF NOT EXISTS soft_delete_account AFTER UPDATE OF deleted_at ON accounts "
            "WHEN OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL BEGIN "
            "UPDATE logins SET deleted_at = NEW.deleted_at WHERE account_id = NEW.id AND deleted_at IS NULL; "
            "UPDATE sessions SET deleted_at = NEW.deleted_at WHERE owner_id = NEW.id AND deleted_at IS NULL; END"
        )
        db.execute(
            "CREATE TRIGGER IF NOT EXISTS soft_delete_session AFTER UPDATE OF deleted_at ON sessions "
            "WHEN OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL BEGIN "
            "UPDATE messages SET deleted_at = NEW.deleted_at WHERE session_id = NEW.id AND deleted_at IS NULL; "
            "UPDATE attachments SET deleted_at = NEW.deleted_at WHERE session_id = NEW.id AND deleted_at IS NULL; END"
        )
        for table in ("accounts", "logins", "sessions", "messages", "attachments"):
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS prevent_delete_{table} BEFORE DELETE ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'Use deleted_at for soft deletion'); END"
            )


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
