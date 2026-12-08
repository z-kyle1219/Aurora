"""聊天表结构、旧库迁移和持久化操作。"""

import json
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from aurora.vision import decode_image
from aurora.learning_capture import LearningChange
from aurora.learning_profile import LearningRecord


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
        db.execute(
            "CREATE TABLE IF NOT EXISTS learning_records ("
            "owner_id TEXT NOT NULL REFERENCES accounts(id), id TEXT NOT NULL, "
            "payload TEXT NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY (owner_id, id))"
        )
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'learning_profiles' AND type = 'table'").fetchone():
            for owner, state in db.execute(
                "SELECT p.owner_id, p.swing_state FROM learning_profiles p "
                "JOIN accounts a ON a.id = p.owner_id WHERE a.deleted_at IS NULL"
            ):
                record = LearningRecord(kind="skill", title="运放输出摆幅", topic="运放输出摆幅",
                                        status=state, detail="从原学习画像迁移的学生自报状态。")
                db.execute("INSERT OR IGNORE INTO learning_records VALUES (?, ?, ?, ?)",
                           (owner, "opamp-swing", record.model_dump_json(), now_ms()))
            db.execute("DROP TRIGGER IF EXISTS clear_deleted_account_profile")
            db.execute("DROP TABLE learning_profiles")
        db.execute(
            "CREATE TRIGGER IF NOT EXISTS clear_deleted_account_records AFTER UPDATE OF deleted_at ON accounts "
            "WHEN OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL BEGIN "
            "DELETE FROM learning_records WHERE owner_id = NEW.id; END"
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


class AccountUnavailable(Exception):
    """账户不存在或已删除。"""


class SessionNotFound(Exception):
    """会话不存在、已删除或不属于当前账户。"""


class ImageNotFound(Exception):
    """图片不存在或当前账户不可访问。"""


class ChatStorage:
    """封装聊天数据查询和 SQLite 事务。"""

    def __init__(self, database: Path, development_owner: str | None) -> None:
        self.database = database
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect(database)) as db:
            initialize(db, development_owner)

    def _session_title(self, db: sqlite3.Connection, session_id: str, owner_id: str) -> str | None:
        row = db.execute(
            "SELECT title FROM sessions WHERE id = ? AND owner_id = ? AND deleted_at IS NULL",
            (session_id, owner_id),
        ).fetchone()
        if row is None:
            raise SessionNotFound
        return row[0]

    def create_session(self, owner_id: str) -> str:
        session_id = str(uuid4())
        with closing(connect(self.database)) as db, db:
            created = db.execute(
                "INSERT INTO sessions (id, owner_id, created_at) "
                "SELECT ?, id, ? FROM accounts WHERE id = ? AND deleted_at IS NULL",
                (session_id, now_ms(), owner_id),
            )
            if not created.rowcount:
                raise AccountUnavailable
        return session_id

    def list_sessions(self, owner_id: str) -> list[dict]:
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute(
                "SELECT id, title, pinned_at FROM sessions WHERE owner_id = ? AND deleted_at IS NULL "
                "ORDER BY pinned_at IS NULL, COALESCE(pinned_at, 0) DESC, rowid DESC",
                (owner_id,),
            ).fetchall()
        return [
            {"session_id": session_id, "title": title, "pinned": pinned_at is not None}
            for session_id, title, pinned_at in rows
        ]

    def update_session(self, session_id: str, owner_id: str, *, title_update: str | None, pinned: bool | None) -> dict:
        """重命名或置顶会话；空标题表示清除手动命名。"""
        with closing(connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT title, pinned_at FROM sessions WHERE id = ? AND owner_id = ? AND deleted_at IS NULL",
                (session_id, owner_id),
            ).fetchone()
            if row is None:
                raise SessionNotFound
            title, pinned_at = row
            if title_update is not None:
                title = title_update or None
                db.execute(
                    "UPDATE sessions SET title = ? WHERE id = ? AND owner_id = ?",
                    (title, session_id, owner_id),
                )
            if pinned is not None:
                pinned_at = time.time() if pinned else None
                db.execute(
                    "UPDATE sessions SET pinned_at = ? WHERE id = ? AND owner_id = ?",
                    (pinned_at, session_id, owner_id),
                )
        return {"session_id": session_id, "title": title, "pinned": pinned_at is not None}

    def delete_session(self, session_id: str, owner_id: str) -> None:
        with closing(connect(self.database)) as db, db:
            deleted = db.execute(
                "UPDATE sessions SET deleted_at = ? WHERE id = ? AND owner_id = ? AND deleted_at IS NULL",
                (now_ms(), session_id, owner_id),
            )
            if not deleted.rowcount:
                raise SessionNotFound

    def get_messages(self, session_id: str, owner_id: str) -> list[tuple]:
        with closing(sqlite3.connect(self.database)) as db:
            self._session_title(db, session_id, owner_id)
            rows = db.execute(
                "SELECT role, kind, content, attachment_id, display_content, confirmed "
                "FROM messages WHERE session_id = ? AND deleted_at IS NULL ORDER BY seq", (session_id,),
            ).fetchall()
        return rows

    def get_image(self, session_id: str, image_id: str, owner_id: str) -> tuple[str, bytes]:
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT a.mime_type, a.data FROM attachments a JOIN sessions s ON s.id = a.session_id "
                "WHERE a.session_id = ? AND a.id = ? AND s.owner_id = ? "
                "AND a.deleted_at IS NULL AND s.deleted_at IS NULL",
                (session_id, image_id, owner_id),
            ).fetchone()
        if row is None:
            raise ImageNotFound
        return row[0], row[1]

    def save_image(self, session_id: str, owner_id: str, image_id: str,
                   mime: str, data: bytes, content: str) -> None:
        with closing(connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._session_title(db, session_id, owner_id)
            created_at = now_ms()
            store_image(db, session_id, image_id, mime, data, created_at)
            append_messages(db, session_id, [{
                "role": "user", "kind": "image", "image_id": image_id, "content": content,
            }], created_at)

    def save_image_result(self, session_id: str, owner_id: str, turn: dict) -> None:
        with closing(connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._session_title(db, session_id, owner_id)
            append_messages(db, session_id, [turn], now_ms())

    def load_for_reply(
        self, session_id: str, owner_id: str, image_id: str | None,
    ) -> tuple[str | None, list[dict], dict[str, tuple[str, int | None]], str | None, bool, str]:
        """恢复文字历史、待确认图片和最近成功绑定的题面。"""
        with closing(sqlite3.connect(self.database)) as db:
            title = self._session_title(db, session_id, owner_id)
            history = [
                {"role": role, "content": content}
                for role, content in db.execute(
                    "SELECT role, content FROM messages WHERE session_id = ? "
                    "AND deleted_at IS NULL AND kind = 'text' ORDER BY seq",
                    (session_id,),
                )
            ]
            image_turns = {}
            image_context = ""
            ambiguous = False
            if image_id is None:
                candidates = db.execute(
                    "SELECT attachment_id FROM messages WHERE session_id = ? "
                    "AND deleted_at IS NULL AND kind = 'image_description' AND confirmed = 0 "
                    "AND seq > COALESCE((SELECT MAX(seq) FROM messages WHERE session_id = ? "
                    "AND deleted_at IS NULL AND kind = 'text'), -1) LIMIT 2",
                    (session_id, session_id),
                ).fetchall()
                ambiguous = len(candidates) > 1
                if len(candidates) == 1:
                    image_id = candidates[0][0]
            if image_id:
                image_turns = {kind: (text, confirmed) for kind, text, confirmed in db.execute(
                    "SELECT kind, content, confirmed FROM messages WHERE session_id = ? "
                    "AND deleted_at IS NULL AND attachment_id = ? AND kind IN ('image', 'image_description')",
                    (session_id, image_id),
                )}
            elif not ambiguous:
                # 旧版绑定只写合成题面，识别描述可用来核对对应关系。
                active = db.execute(
                    "SELECT t.content FROM messages AS t JOIN messages AS d "
                    "ON d.session_id = t.session_id AND d.seq < t.seq "
                    "AND d.kind = 'image_description' AND d.confirmed = 1 AND d.deleted_at IS NULL "
                    "AND (d.attachment_id = t.attachment_id OR "
                    "(t.attachment_id IS NULL AND instr(t.content, char(10) || "
                    "'电路图识别描述：' || char(10) || d.content) > 0)) "
                    "WHERE t.session_id = ? AND t.deleted_at IS NULL AND t.kind = 'text' "
                    "AND t.role = 'user' AND t.display_content IS NOT NULL "
                    "ORDER BY t.seq DESC LIMIT 1", (session_id,),
                ).fetchone()
                if active:
                    image_context = active[0]
        return title, history, image_turns, image_id, ambiguous, image_context

    def learning_records(self, owner_id: str) -> list[dict]:
        """按更新时间返回该账号的学习记录。"""
        with closing(connect(self.database)) as db:
            return [
                {"id": record_id, **json.loads(payload), "updated_at": updated_at}
                for record_id, payload, updated_at in db.execute(
                    "SELECT id, payload, updated_at FROM learning_records WHERE owner_id = ? "
                    "ORDER BY updated_at DESC, id", (owner_id,),
                )
            ]

    def save_learning_record(self, owner_id: str, record: LearningRecord,
                             record_id: str | None = None) -> dict | None:
        """新增记录或更新已有记录，偏好每账号保留一份。"""
        with closing(connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM accounts WHERE id = ? AND deleted_at IS NULL",
                              (owner_id,)).fetchone():
                raise AccountUnavailable
            payload, updated_at = record.model_dump_json(), now_ms()
            if record_id is not None:
                updated = db.execute(
                    "UPDATE learning_records SET payload = ?, updated_at = ? "
                    "WHERE owner_id = ? AND id = ? AND json_extract(payload, '$.kind') = ?",
                    (payload, updated_at, owner_id, record_id, record.kind),
                )
                if not updated.rowcount:
                    return None
            else:
                record_id = "preferences" if record.kind == "preference" else uuid4().hex
                db.execute(
                    "INSERT INTO learning_records VALUES (?, ?, ?, ?) ON CONFLICT(owner_id, id) "
                    "DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
                    (owner_id, record_id, payload, updated_at),
                )
            return {"id": record_id, **record.model_dump(mode="json"), "updated_at": updated_at}

    def delete_learning_record(self, owner_id: str, record_id: str) -> bool:
        """删除该账号的一条学习记录。"""
        with closing(connect(self.database)) as db, db:
            return bool(db.execute("DELETE FROM learning_records WHERE owner_id = ? AND id = ?",
                                   (owner_id, record_id)).rowcount)

    def apply_learning_changes(self, session_id: str | None, owner_id: str, changes: list[LearningChange],
                               snapshot: list[dict]) -> int:
        """合并提取结果，保护提取期间发生的编辑和删除。"""
        def identity(record: dict) -> tuple[str, str, str]:
            kind = record["kind"]
            return (kind, record["topic"].casefold(),
                    record["title"].casefold() if kind in {"goal", "task"} else "")

        previous = {record["id"]: record for record in snapshot}
        applied = 0
        with closing(connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if session_id is not None:
                self._session_title(db, session_id, owner_id)
            elif not db.execute("SELECT 1 FROM accounts WHERE id = ? AND deleted_at IS NULL",
                                (owner_id,)).fetchone():
                raise AccountUnavailable
            current = {
                record_id: {"id": record_id, **json.loads(payload), "updated_at": updated_at}
                for record_id, payload, updated_at in db.execute(
                    "SELECT id, payload, updated_at FROM learning_records WHERE owner_id = ?", (owner_id,),
                )
            }
            for change in changes:
                payload = change.record.model_dump(mode="json")
                key = identity(payload)
                matches = [item["id"] for item in current.values() if identity(item) == key]
                target = change.target_id or (matches[0] if len(matches) == 1 else None)
                if any(record_id != target for record_id in matches):
                    continue
                if target is None and any(identity(item) == key for item in previous.values()):
                    continue
                old = current.get(target)
                if target is not None and (old is None or old != previous.get(target)):
                    continue
                if old:
                    if old.get("evidence") == change.evidence:
                        continue
                    if old.get("origin") == "correction" and not change.correction:
                        continue
                    if old["status"] == "已掌握" and not change.correction:
                        continue
                    if change.record.kind == "preference":
                        for field in ("presentation", "guidance"):
                            if field not in change.record.model_fields_set:
                                payload[field] = old[field]
                target = target or ("preferences" if change.record.kind == "preference" else uuid4().hex)
                payload.update(
                    origin="management" if session_id is None else
                    ("correction" if change.correction else "conversation"),
                    evidence=change.evidence,
                    source_session_id=session_id or (old or {}).get("source_session_id"),
                )
                updated_at = now_ms()
                db.execute(
                    "INSERT INTO learning_records VALUES (?, ?, ?, ?) ON CONFLICT(owner_id, id) "
                    "DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
                    (owner_id, target, json.dumps(payload, ensure_ascii=False), updated_at),
                )
                current[target] = {"id": target, **payload, "updated_at": updated_at}
                applied += 1
        return applied

    def commit_turn(self, session_id: str, owner_id: str, turns: list[dict], *,
                    image_id: str | None, title: str | None) -> None:
        """同时提交图片确认、问答和标题。"""
        with closing(connect(self.database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._session_title(db, session_id, owner_id)
            if image_id:
                db.execute(
                    "UPDATE messages SET confirmed = 1 WHERE session_id = ? "
                    "AND attachment_id = ? AND kind = 'image_description'",
                    (session_id, image_id),
                )
            append_messages(db, session_id, turns, now_ms())
            db.execute(
                "UPDATE sessions SET title = ? WHERE id = ? AND owner_id = ?",
                (title, session_id, owner_id),
            )
