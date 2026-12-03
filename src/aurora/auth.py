"""本机聊天的账号与登录态。"""

import hashlib
import hmac
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, StrictStr

COOKIE = "aurora_login"
LOGIN_TTL = 7 * 86400
_DUMMY_SALT = secrets.token_bytes(16)
_DUMMY_HASH = secrets.token_bytes(64)


class Credentials(BaseModel):
    nickname: StrictStr
    password: StrictStr


def _password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def create_auth_router(database: Path, development_owner: str | None) -> APIRouter:
    """注册账号路由并提供聊天请求的身份查询。"""
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS accounts ("
                   "id TEXT PRIMARY KEY, nickname TEXT NOT NULL UNIQUE, "
                   "salt BLOB NOT NULL, password_hash BLOB NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS logins ("
                   "token_hash TEXT PRIMARY KEY, account_id TEXT NOT NULL, expires_at INTEGER NOT NULL)")
    router = APIRouter(prefix="/api/v1/auth")

    def start_login(db: sqlite3.Connection, request: Request, response: Response, account_id: str) -> None:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        db.execute("DELETE FROM logins WHERE expires_at <= ? OR token_hash = ?",
                   (now, _token_hash(request.cookies.get(COOKIE, ""))))
        db.execute("INSERT INTO logins VALUES (?, ?, ?)", (_token_hash(token), account_id, now + LOGIN_TTL))
        response.set_cookie(COOKIE, token, max_age=LOGIN_TTL, httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")

    @router.post("/register", status_code=201)
    def register(body: Credentials, request: Request, response: Response) -> dict:
        nickname = body.nickname.strip()
        if not 1 <= len(nickname) <= 32 or not 8 <= len(body.password) <= 128:
            raise _error(422, "invalid_credentials", "昵称需为 1 至 32 字符，密码需为 8 至 128 字符")
        salt = secrets.token_bytes(16)
        account_id = uuid4().hex
        password_hash = _password_hash(body.password, salt)
        with closing(sqlite3.connect(database)) as db, db:
            result = db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?) ON CONFLICT(nickname) DO NOTHING",
                                (account_id, nickname, salt, password_hash))
            if not result.rowcount:
                raise _error(409, "nickname_taken", "该昵称已被使用")
            start_login(db, request, response, account_id)
        return {"nickname": nickname}

    @router.post("/login")
    def login(body: Credentials, request: Request, response: Response) -> dict:
        nickname = body.nickname.strip()
        with closing(sqlite3.connect(database)) as db, db:
            row = db.execute("SELECT id, salt, password_hash FROM accounts WHERE nickname = ?",
                             (nickname,)).fetchone()
            if len(body.password) > 128:
                raise _error(401, "invalid_credentials", "昵称或密码错误")
            salt, expected = row[1:] if row else (_DUMMY_SALT, _DUMMY_HASH)
            matches = hmac.compare_digest(expected, _password_hash(body.password, salt))
            if row is None or not matches:
                raise _error(401, "invalid_credentials", "昵称或密码错误")
            start_login(db, request, response, row[0])
        return {"nickname": nickname}

    @router.get("/me")
    def me(request: Request) -> dict:
        _, nickname = current_account(request, database, development_owner)
        return {"nickname": nickname}

    @router.post("/logout", status_code=204)
    def logout(request: Request, response: Response) -> None:
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("DELETE FROM logins WHERE token_hash = ?", (_token_hash(request.cookies.get(COOKIE, "")),))
        response.delete_cookie(COOKIE, httponly=True, samesite="strict")

    return router


def current_account(request: Request, database: Path, development_owner: str | None) -> tuple[str, str]:
    """读取请求身份。开发身份仅在应用工厂显式启用时可用。"""
    token = request.cookies.get(COOKIE)
    if token:
        with closing(sqlite3.connect(database)) as db:
            row = db.execute(
                "SELECT accounts.id, nickname FROM logins JOIN accounts ON accounts.id = logins.account_id "
                "WHERE token_hash = ? AND expires_at > ?", (_token_hash(token), int(time.time())),
            ).fetchone()
        if row is not None:
            return row
    if development_owner is not None:
        return development_owner, "本机账号"
    raise _error(401, "authentication_required", "请先登录")
