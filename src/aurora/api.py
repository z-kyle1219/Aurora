"""同步聊天 HTTP API（默认仅本机，可通过环境变量放行指定域名）。"""

import argparse
import json
import logging
import os
import re
from pathlib import Path
from time import perf_counter
from urllib.parse import quote
from uuid import uuid4

import uvicorn
import anyio
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictStr, model_validator
from starlette.exceptions import HTTPException as StarletteHTTPException

from aurora import auth
from aurora.chat_service import ChatError, ChatService
from aurora.chat_storage import AccountUnavailable, ChatStorage, ImageNotFound, SessionNotFound
from aurora.context_budget import ContextBudgetExceeded
from aurora.diagnostics import log_event, request_id
from aurora.learning_capture import LearningManagement, capture_learning
from aurora.learning_profile import LearningRecord
from aurora.vector_store import VectorStore

_MAX_BODY = 65536
_TITLE_MAX = 60
_CHAT_ERROR_STATUS = {
    "service_not_ready": 503,
    "invalid_image": 422,
    "image_confirmation_unavailable": 409,
    "image_selection_required": 409,
    "upstream_error": 502,
}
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


class LearningQuery(BaseModel):
    content: StrictStr = Field(min_length=1, max_length=4000, pattern=r"\S")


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
    image_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message}},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def create_app(database: Path, store: VectorStore | None, *, owner_id: str | None = "dev-user") -> FastAPI:
    """创建本机应用，兼容已有 SQLite 文件。"""
    storage = ChatStorage(database, owner_id)
    chat = ChatService(storage, store)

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

    sessions = "/api/v1/sessions"
    messages = sessions + "/{session_id}/messages"
    images = sessions + "/{session_id}/images"
    learning = "/api/v1/learning"

    @app.get(learning)
    def list_learning(owner_id: str = Depends(resolve_owner)) -> dict:
        return {"records": storage.learning_records(owner_id)}

    @app.post(learning + "/manage")
    def manage_learning(body: LearningQuery, owner_id: str = Depends(resolve_owner)) -> dict:
        records = storage.learning_records(owner_id)
        proposal = capture_learning(body.content, records, "", "", manage=True)
        if not isinstance(proposal, LearningManagement):
            raise ChatError("upstream_error", "暂时无法处理学习画像，请重试")
        if len(proposal.clarify_ids) >= 2:
            names = [record["title"] or "学习偏好" for record in records
                     if record["id"] in proposal.clarify_ids]
            return {"answer": "请在下一条消息中写明要修改的条目和新内容：" + "、".join(names), "updated": 0}
        changes = proposal.changes
        updated = storage.apply_learning_changes(None, owner_id, changes, records) if changes else 0
        return {"answer": proposal.answer, "updated": updated}

    @app.post(learning, status_code=201)
    def create_learning(body: LearningRecord, owner_id: str = Depends(resolve_owner)) -> dict:
        return storage.save_learning_record(owner_id, body)

    @app.put(learning + "/{record_id}")
    def update_learning(record_id: str, body: LearningRecord,
                        owner_id: str = Depends(resolve_owner)) -> dict:
        record = storage.save_learning_record(owner_id, body, record_id)
        if record is None:
            raise HTTPException(404, "学习记录不存在")
        return record

    @app.delete(learning + "/{record_id}", status_code=204)
    def delete_learning(record_id: str, owner_id: str = Depends(resolve_owner)) -> Response:
        if not storage.delete_learning_record(owner_id, record_id):
            raise HTTPException(404, "学习记录不存在")
        return Response(status_code=204)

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

    @app.exception_handler(ChatError)
    @app.exception_handler(ContextBudgetExceeded)
    @app.exception_handler(AccountUnavailable)
    @app.exception_handler(SessionNotFound)
    @app.exception_handler(ImageNotFound)
    async def chat_error(
        request: Request, exc: ChatError | ContextBudgetExceeded | AccountUnavailable | SessionNotFound | ImageNotFound,
    ) -> JSONResponse:
        return chat_error_response(exc)

    def chat_error_response(
        exc: ChatError | ContextBudgetExceeded | AccountUnavailable | SessionNotFound | ImageNotFound,
    ) -> JSONResponse:
        if isinstance(exc, ChatError):
            return _error(_CHAT_ERROR_STATUS[exc.code], exc.code, str(exc))
        if isinstance(exc, ContextBudgetExceeded):
            return _error(413, "context_budget_exceeded", str(exc))
        if isinstance(exc, AccountUnavailable):
            return _error(401, "authentication_required", "请先登录")
        if isinstance(exc, SessionNotFound):
            return _error(404, "session_not_found", "会话不存在或已失效")
        return _error(404, "image_not_found", "图片不存在或已失效")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> dict:
        chat.require_ready()
        return {"status": "ready"}

    @app.post(sessions, status_code=201)
    def create_session(owner_id: str = Depends(resolve_owner)) -> dict:
        return {"session_id": storage.create_session(owner_id)}

    @app.get(sessions)
    def list_sessions(owner_id: str = Depends(resolve_owner)) -> dict:
        return {"sessions": storage.list_sessions(owner_id)}

    @app.patch(sessions + "/{session_id}")
    def update_session(session_id: str, body: SessionUpdate, owner_id: str = Depends(resolve_owner)) -> dict:
        """重命名或置顶会话；空标题表示清除手动命名。"""
        title = " ".join(body.title.split())[:_TITLE_MAX] if body.title is not None else None
        with chat.session_operation(session_id):
            return storage.update_session(session_id, owner_id, title_update=title, pinned=body.pinned)

    @app.delete(sessions + "/{session_id}", status_code=204)
    def delete_session(session_id: str, owner_id: str = Depends(resolve_owner)) -> Response:
        with chat.session_operation(session_id):
            storage.delete_session(session_id, owner_id)
        return Response(status_code=204)

    @app.get(messages)
    def get_messages(session_id: str, request: Request, owner_id: str = Depends(resolve_owner)) -> dict:
        rows = storage.get_messages(session_id, owner_id)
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
        mime, data = storage.get_image(session_id, image_id, owner_id)
        return Response(content=data, media_type=mime, headers={"X-Content-Type-Options": "nosniff"})

    @app.post(images)
    def inspect_image(session_id: str, body: ImageInput, owner_id: str = Depends(resolve_owner)) -> ImageDraft:
        image_id, draft = chat.inspect_image(session_id, owner_id, body.image, body.content)
        return ImageDraft(image_id=image_id, **vars(draft))

    @app.post(messages)
    def send_message(session_id: str, body: MessageInput, owner_id: str = Depends(resolve_owner)) -> AssistantReply:
        return assistant_reply(chat.send_message(session_id, owner_id, body.content, body.image_id))

    def assistant_reply(result: dict) -> AssistantReply:
        return AssistantReply(
            content=result["answer"],
            title=result["title"],
            image_id=result["image_id"],
            circuit_type=result["circuit_type"],
            retrieval_sources=[
                RetrievalSource(source=hit.chunk.source, heading=hit.chunk.heading or None)
                for hit in result["hits"] or ()
            ],
        )

    @app.post(messages + "/stream")
    async def stream_message(session_id: str, body: MessageInput,
                             owner_id: str = Depends(resolve_owner)) -> StreamingResponse:
        async def events():
            sender, receiver = anyio.create_memory_object_stream[str](8)

            def send(event: str, data: dict) -> None:
                packet = json.dumps({"type": event, **data}, ensure_ascii=False)
                anyio.from_thread.run(sender.send, f"data: {packet}\n\n")

            def produce() -> None:
                try:
                    result = chat.send_message(
                        session_id, owner_id, body.content, body.image_id,
                        on_delta=lambda text: send("delta", {"text": text}),
                        before_commit=anyio.from_thread.check_cancelled,
                    )
                    send("done", {"reply": assistant_reply(result).model_dump()})
                except (ChatError, ContextBudgetExceeded, AccountUnavailable, SessionNotFound) as exc:
                    response = chat_error_response(exc)
                    send("error", json.loads(response.body))
                except Exception:
                    _LOG.exception("Streaming reply failed")
                    send("error", {"error": {"code": "internal_error", "message": "助教暂时无法回答，请重试"}})

            async def run_producer() -> None:
                async with sender:
                    await anyio.to_thread.run_sync(produce, abandon_on_cancel=True)

            async with anyio.create_task_group() as tasks:
                tasks.start_soon(run_producer)
                try:
                    async with receiver:
                        async for packet in receiver:
                            yield packet
                finally:
                    tasks.cancel_scope.cancel()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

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
