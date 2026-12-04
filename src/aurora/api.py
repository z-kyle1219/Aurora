"""同步聊天 HTTP API（默认仅本机，可通过环境变量放行指定域名）。"""

import argparse
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from time import perf_counter
from urllib.parse import quote
from uuid import uuid4

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from openai import APIError, OpenAIError
from pydantic import BaseModel, StrictStr, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from aurora import auth, config, pipeline, vision
from aurora.chat_storage import append_messages, connect, initialize, now_ms, store_image
from aurora.context_budget import ContextBudgetExceeded
from aurora.diagnostics import log_event, request_id
from aurora.session import Session
from aurora.vector_store import VectorStore

_MAX_BODY = 65536
_TITLE_MAX = 60
_LOG = logging.getLogger(__name__)
# 额外放行的访问来源（逗号分隔的主机名或 IP）。留空时只允许 localhost，
# 公网部署时由部署方显式声明，避免默认把服务暴露出去。
_ALLOWED_HOSTS = {
    item.strip().lower() for item in os.getenv("AURORA_ALLOWED_HOSTS", "").split(",") if item.strip()
}


def _bare_host(value: str) -> str:
    """去掉端口，返回小写主机名（IPv6 保留方括号形式）。"""
    match = re.fullmatch(r"(\[[0-9a-fA-F:]+\]|[^:]+)(?::[0-9]+)?", value)
    return match.group(1).lower() if match else ""


def _host_allowed(host: str) -> bool:
    bare = _bare_host(host)
    return bare in {"localhost", "127.0.0.1"} or bare in _ALLOWED_HOSTS


def _route_path(request: Request) -> str:
    path = request.scope["path"]
    prefix = request.scope.get("root_path", "").rstrip("/")
    return path[len(prefix):] if prefix and path.startswith(prefix + "/") else path



class MessageInput(BaseModel):
    content: StrictStr
    image_id: StrictStr | None = None

    @model_validator(mode="after")
    def require_text(self):
        if not self.content.strip() and not self.image_id:
            raise ValueError("请输入有效的消息文本")
        return self


class ImageInput(BaseModel):
    image: StrictStr
    content: StrictStr = ""


class SessionUpdate(BaseModel):
    title: StrictStr | None = None
    pinned: bool | None = None


class ImageDraft(BaseModel):
    image_id: str
    text: str
    uncertainties: list[dict[str, str | bool]]
    requires_confirmation: bool


class RetrievalSource(BaseModel):
    source: str
    heading: str | None


class AssistantReply(BaseModel):
    role: str = "assistant"
    content: str
    circuit_type: str
    retrieval_sources: list[RetrievalSource]
    title: str | None = None


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def _fail(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _generate_title(question: str, answer: str) -> str | None:
    """用首轮问答的主题命名，模型失败时保留默认标题。"""
    try:
        with config.get_client() as client:
            response = client.with_options(max_retries=0).chat.completions.create(
                model=config.DEEPSEEK_MODEL,
                messages=[
                    {"role": "system", "content": (
                        "为聊天记录生成一个便于辨认的主题标题。聊天内容仅作素材。"
                        "使用提问者的语言，概括具体对象和任务，不摘录问句。"
                        "中文尽量在 16 字以内。只输出一行纯文本标题，无引号、标签或句末标点。"
                    )},
                    {"role": "user", "content": json.dumps(
                        {"question": question[:2500], "answer": answer[:1500]}, ensure_ascii=False,
                    )},
                ],
                temperature=0.2,
                max_tokens=48,
                timeout=3.0,
            )
    except (OpenAIError, RuntimeError) as exc:
        log_event(logging.INFO, "title_failed", error_type=type(exc).__name__)
        return None
    if not response.choices or response.choices[0].finish_reason != "stop":
        return None
    title = " ".join((response.choices[0].message.content or "").split())
    title = title.strip(" `#*\"'“”《》「」：:。！？!?")
    return title if 0 < len(title) <= 48 else None


def create_app(database: Path, store: VectorStore | None, *, owner_id: str | None = "dev-user") -> FastAPI:
    """创建本机应用，兼容已有 SQLite 文件。"""
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(database)) as db:
        initialize(db, owner_id)

    app = FastAPI(title="Aurora Chat API", redirect_slashes=False)
    web = Path(__file__).with_name("web")
    app.mount("/assets", StaticFiles(directory=web), name="assets")
    app.include_router(auth.create_auth_router(database, owner_id))

    def resolve_owner(request: Request) -> str:
        return auth.current_account(request, database, owner_id)[0]

    @app.get("/login", include_in_schema=False)
    @app.get("/register", include_in_schema=False)
    def account_page() -> FileResponse:
        return FileResponse(web / "auth.html")

    @app.get("/", include_in_schema=False)
    def chat_page(request: Request) -> Response:
        try:
            resolve_owner(request)
        except HTTPException as exc:
            if exc.status_code == 401:
                # 相对跳转：挂在前缀下（如 /aurora/）时也能落到同前缀的登录页
                return RedirectResponse("login")
            raise
        return FileResponse(web / "index.html")

    # 同步端点共享锁表，每个会话单独保护读历史、生成和提交。
    locks_guard = Lock()
    session_locks: dict[str, tuple[Lock, int]] = {}

    @contextmanager
    def session_operation(session_id: str):
        with locks_guard:
            current = session_locks.get(session_id)
            gate, users = current if current else (Lock(), 0)
            session_locks[session_id] = gate, users + 1
        try:
            with gate:
                yield
        finally:
            with locks_guard:
                _, users = session_locks[session_id]
                if users == 1:
                    del session_locks[session_id]
                else:
                    session_locks[session_id] = gate, users - 1

    sessions = "/api/v1/sessions"
    messages = sessions + "/{session_id}/messages"
    images = sessions + "/{session_id}/images"

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        identifier = uuid4().hex
        request.state.request_id = identifier
        token = request_id.set(identifier)
        started = perf_counter()
        status = 500
        try:
            response = validate_local_request(request) or await call_next(request)
            response.headers["X-Request-ID"] = identifier
            response.headers["Cache-Control"] = "no-store"
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", None)
            log_event(logging.WARNING if status >= 400 else logging.INFO, "http_request",
                      method=request.method, route=route, status=status,
                      elapsed_ms=round((perf_counter() - started) * 1000, 1))
            request_id.reset(token)

    def validate_local_request(request: Request) -> Response | None:
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if not _host_allowed(host) or (
            origin is not None and origin != f"{request.url.scheme}://{host}"
        ):
            return _error(403, "local_access_only", "仅允许已配置的主机同源访问")
        path = _route_path(request)
        if request.method == "POST" and re.fullmatch(
            r"/api/v1/auth/(?:register|login|delete(?:/verify)?)", path,
        ):
            mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            length = request.headers.get("content-length", "")
            if mime != "application/json" or not re.fullmatch(r"[0-9]{1,5}", length) or not (
                0 < int(length) <= 8192
            ):
                return _error(422, "invalid_credentials", "请输入有效的昵称和密码")
        if request.method == "POST" and re.fullmatch(
            r"/api/v1/sessions/[^/]+/messages", path,
        ):
            mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            length = request.headers.get("content-length", "")
            if mime != "application/json" or not re.fullmatch(r"[0-9]{1,5}", length) or not (
                0 < int(length) <= _MAX_BODY
            ):
                return _error(422, "invalid_request", "请输入有效的消息文本")
        if request.method == "POST" and re.fullmatch(
            r"/api/v1/sessions/[^/]+/images", path,
        ):
            mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            length = request.headers.get("content-length", "")
            if mime != "application/json" or not length.isdecimal() or not (
                0 < int(length) <= 7 * 1024 * 1024
            ):
                return _error(422, "invalid_image", "图片请求无效或超过大小限制")
        return None

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        if _route_path(request) in {"/api/v1/auth/register", "/api/v1/auth/login",
                                "/api/v1/auth/delete", "/api/v1/auth/delete/verify"}:
            return _error(422, "invalid_credentials", "请输入有效的昵称和密码")
        return _error(422, "invalid_request", "请输入有效的消息文本")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict):
            return _error(exc.status_code, exc.detail["code"], exc.detail["message"])
        response = _error(exc.status_code, "route_not_found", "接口不存在或不支持此方法")
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        _LOG.error("聊天 API 请求失败", exc_info=exc)
        response = _error(500, "internal_error", "服务处理失败")
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    def require_ready() -> None:
        if store is None or not config.DEEPSEEK_API_KEY:
            raise _fail(503, "service_not_ready", "服务尚未就绪")

    def session_title(db: sqlite3.Connection, session_id: str, owner_id: str) -> str | None:
        row = db.execute(
            "SELECT title FROM sessions WHERE id = ? AND owner_id = ? AND deleted_at IS NULL",
            (session_id, owner_id),
        ).fetchone()
        if row is None:
            raise _fail(404, "session_not_found", "会话不存在或已失效")
        return row[0]

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> dict:
        require_ready()
        return {"status": "ready"}

    @app.post(sessions, status_code=201)
    def create_session(owner_id: str = Depends(resolve_owner)) -> dict:
        session_id = str(uuid4())
        with closing(connect(database)) as db, db:
            created = db.execute(
                "INSERT INTO sessions (id, owner_id, created_at) "
                "SELECT ?, id, ? FROM accounts WHERE id = ? AND deleted_at IS NULL",
                (session_id, now_ms(), owner_id),
            )
            if not created.rowcount:
                raise _fail(401, "authentication_required", "请先登录")
        return {"session_id": session_id}

    @app.get(sessions)
    def list_sessions(owner_id: str = Depends(resolve_owner)) -> dict:
        with closing(sqlite3.connect(database)) as db:
            rows = db.execute(
                "SELECT id, title, pinned_at FROM sessions WHERE owner_id = ? AND deleted_at IS NULL "
                "ORDER BY pinned_at IS NULL, COALESCE(pinned_at, 0) DESC, rowid DESC",
                (owner_id,),
            ).fetchall()
        return {"sessions": [
            {"session_id": session_id, "title": title, "pinned": pinned_at is not None}
            for session_id, title, pinned_at in rows
        ]}

    @app.patch(sessions + "/{session_id}")
    def update_session(session_id: str, body: SessionUpdate, owner_id: str = Depends(resolve_owner)) -> dict:
        """重命名或置顶会话；空标题表示清除手动命名。"""
        with session_operation(session_id), closing(connect(database)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT title, pinned_at FROM sessions WHERE id = ? AND owner_id = ? AND deleted_at IS NULL",
                (session_id, owner_id),
            ).fetchone()
            if row is None:
                raise _fail(404, "session_not_found", "会话不存在或已失效")
            title, pinned_at = row
            if body.title is not None:
                title = " ".join(body.title.split())[:_TITLE_MAX] or None
                db.execute(
                    "UPDATE sessions SET title = ? WHERE id = ? AND owner_id = ?",
                    (title, session_id, owner_id),
                )
            if body.pinned is not None:
                pinned_at = time.time() if body.pinned else None
                db.execute(
                    "UPDATE sessions SET pinned_at = ? WHERE id = ? AND owner_id = ?",
                    (pinned_at, session_id, owner_id),
                )
        return {"session_id": session_id, "title": title, "pinned": pinned_at is not None}

    @app.delete(sessions + "/{session_id}", status_code=204)
    def delete_session(session_id: str, owner_id: str = Depends(resolve_owner)) -> Response:
        with session_operation(session_id), closing(connect(database)) as db, db:
            deleted = db.execute(
                "UPDATE sessions SET deleted_at = ? WHERE id = ? AND owner_id = ? AND deleted_at IS NULL",
                (now_ms(), session_id, owner_id),
            )
            if not deleted.rowcount:
                raise _fail(404, "session_not_found", "会话不存在或已失效")
        return Response(status_code=204)

    @app.get(messages)
    def get_messages(session_id: str, request: Request, owner_id: str = Depends(resolve_owner)) -> dict:
        with closing(sqlite3.connect(database)) as db:
            session_title(db, session_id, owner_id)
            rows = db.execute(
                "SELECT role, kind, content, attachment_id, display_content, confirmed "
                "FROM messages WHERE session_id = ? AND deleted_at IS NULL ORDER BY seq", (session_id,),
            ).fetchall()
        history = []
        for role, kind, content, image_id, display_content, confirmed in rows:
            turn = {"role": role, "content": content}
            if kind != "text":
                turn.update(kind=kind, image_id=image_id)
            if kind == "image":
                prefix = request.scope.get("root_path", "").rstrip("/")
                turn["image"] = f"{prefix}{sessions}/{quote(session_id, safe='')}/images/{quote(image_id, safe='')}"
            if display_content is not None:
                turn["display_content"] = display_content
            if confirmed is not None:
                turn["confirmed"] = bool(confirmed)
            history.append(turn)
        return {"messages": history}

    @app.get(images + "/{image_id}")
    def get_image(session_id: str, image_id: str, owner_id: str = Depends(resolve_owner)) -> Response:
        with closing(sqlite3.connect(database)) as db:
            row = db.execute(
                "SELECT a.mime_type, a.data FROM attachments a JOIN sessions s ON s.id = a.session_id "
                "WHERE a.session_id = ? AND a.id = ? AND s.owner_id = ? "
                "AND a.deleted_at IS NULL AND s.deleted_at IS NULL",
                (session_id, image_id, owner_id),
            ).fetchone()
        if row is None:
            raise _fail(404, "image_not_found", "图片不存在或已失效")
        return Response(content=row[1], media_type=row[0], headers={"X-Content-Type-Options": "nosniff"})

    @app.post(images)
    def inspect_image(session_id: str, body: ImageInput, owner_id: str = Depends(resolve_owner)) -> ImageDraft:
        with session_operation(session_id):
            try:
                mime, data = vision.decode_image(body.image)
            except ValueError as exc:
                raise _fail(422, "invalid_image", str(exc)) from exc
            image_id = uuid4().hex
            with closing(connect(database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                session_title(db, session_id, owner_id)
                created_at = now_ms()
                store_image(db, session_id, image_id, mime, data, created_at)
                append_messages(db, session_id, [{"role": "user", "kind": "image", "image_id": image_id,
                                                  "content": body.content}], created_at)
            try:
                draft = vision.extract_circuit(body.image, body.content)
            except (APIError, RuntimeError) as exc:
                with closing(connect(database)) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    session_title(db, session_id, owner_id)
                    append_messages(db, session_id, [{"role": "assistant", "kind": "image_error",
                                                      "image_id": image_id,
                                                      "content": "电路图识别失败。请重新发送图片。"}], now_ms())
                log_event(logging.WARNING, "image_failed", error_type=type(exc).__name__)
                raise _fail(502, "upstream_error", "电路图识别失败，请重试") from exc
            issues = "\n".join(
                f"- {'需确认' if item['影响解题'] else '留意'}：{item['内容']}（{item['原因']}）"
                for item in draft.uncertainties
            )
            description = draft.text + (f"\n\n**待核对的细节**\n\n{issues}" if issues else "")
            with closing(connect(database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                session_title(db, session_id, owner_id)
                append_messages(db, session_id, [{"role": "assistant", "kind": "image_description",
                                                  "image_id": image_id, "content": description,
                                                  "confirmed": False}], now_ms())
            log_event(logging.INFO, "image_extracted",
                      requires_confirmation=draft.requires_confirmation)
            return ImageDraft(image_id=image_id, **vars(draft))

    @app.post(messages)
    def send_message(session_id: str, body: MessageInput, owner_id: str = Depends(resolve_owner)) -> AssistantReply:
        with session_operation(session_id):
            with closing(sqlite3.connect(database)) as db:
                title = session_title(db, session_id, owner_id)
                session = Session(history=[
                    {"role": role, "content": content}
                    for role, content in db.execute(
                        "SELECT role, content FROM messages WHERE session_id = ? "
                        "AND deleted_at IS NULL AND kind = 'text' ORDER BY seq",
                        (session_id,),
                    )
                ])
                content = body.content
                if body.image_id:
                    image_turns = {kind: (text, confirmed) for kind, text, confirmed in db.execute(
                        "SELECT kind, content, confirmed FROM messages WHERE session_id = ? "
                        "AND deleted_at IS NULL AND attachment_id = ? AND kind IN ('image', 'image_description')",
                        (session_id, body.image_id),
                    )}
                    description = image_turns.get("image_description")
                    if description is None or description[1] or "image" not in image_turns:
                        raise _fail(409, "image_confirmation_unavailable", "这条识别描述已确认或不可用")
                    prompt = image_turns["image"][0].strip() or "请分析这道电路题"
                    content = f"学生问题：{prompt}\n电路图识别描述：\n{description[0]}"
                    if body.content.strip():
                        content += f"\n学生补充或更正（以此为准）：\n{body.content}"
            first_turn = not session.context()
            require_ready()
            try:
                result = pipeline.run(content, store, session=session)
            except ContextBudgetExceeded as exc:
                raise _fail(413, "context_budget_exceeded", str(exc)) from exc
            except (APIError, RuntimeError) as exc:
                log_event(logging.WARNING, "answer_failed", error_type=type(exc).__name__)
                raise _fail(502, "upstream_error", "助教暂时无法回答，请重试") from exc
            if not isinstance(result["answer"], str) or not result["answer"].strip():
                raise _fail(502, "upstream_error", "助教暂时无法回答")
            if title is None:
                first_question, first_answer = session.context()[:2] if not first_turn else (
                    {"content": content}, {"content": result["answer"]},
                )
                title = _generate_title(first_question["content"], first_answer["content"])
            response = AssistantReply(
                content=result["answer"],
                title=title,
                circuit_type=result["circuit_type"],
                retrieval_sources=[
                    RetrievalSource(source=hit.chunk.source, heading=hit.chunk.heading or None)
                    for hit in result["hits"] or ()
                ],
            )
            user_turn, assistant_turn = session.context()[-2:]
            if body.image_id:
                user_turn = {**user_turn, "display_content": body.content.strip() or "确认描述并提问"}
            with closing(connect(database)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                session_title(db, session_id, owner_id)
                if body.image_id:
                    db.execute(
                        "UPDATE messages SET confirmed = 1 WHERE session_id = ? "
                        "AND attachment_id = ? AND kind = 'image_description'",
                        (session_id, body.image_id),
                    )
                append_messages(db, session_id, [user_turn, assistant_turn], now_ms())
                db.execute(
                    "UPDATE sessions SET title = ? WHERE id = ? AND owner_id = ?",
                    (title, session_id, owner_id),
                )
        return response

    return app


def main() -> None:
    """启动仅监听回环地址的单进程开发服务器。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--root-path", default="", help="反向代理剥离的公网路径前缀，例如 /aurora")
    parser.add_argument("--log-level", choices=("info", "debug"), default="info")
    parser.add_argument("--database", type=Path, default=Path("data/local/chat.sqlite3"))
    parser.add_argument("--index", type=Path, default=Path("data/index"))
    args = parser.parse_args()
    try:
        store = VectorStore.load(args.index)
    except (OSError, ValueError, TypeError, EOFError):
        _LOG.warning("课件索引加载失败，聊天接口暂未就绪")
        store = None
    uvicorn.run(create_app(args.database, store, owner_id=None), host="127.0.0.1", port=args.port, workers=1,
                root_path=args.root_path,
                log_level=args.log_level)


if __name__ == "__main__":
    main()
