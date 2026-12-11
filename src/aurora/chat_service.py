"""单进程聊天编排，协调会话操作、模型调用和持久化。"""

import json
import logging
import re
from sqlite3 import Error as SQLiteError
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock
from uuid import uuid4

from openai import APIError, OpenAIError

from aurora import config, pipeline, vision
from aurora.chat_storage import AccountUnavailable, ChatStorage, SessionNotFound
from aurora.context_budget import ContextBudgetExceeded
from aurora.diagnostics import log_event, timed_stage
from aurora.learning_capture import CLARIFICATION_PREFIX, capture_learning
from aurora.session import Session
from aurora.vector_store import VectorStore


class ChatError(Exception):
    """聊天流程失败，错误码由 HTTP 层映射。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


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


class ChatService:
    def __init__(self, storage: ChatStorage, store: VectorStore | None) -> None:
        self.storage = storage
        self.store = store
        self._locks_guard = Lock()
        self._session_locks: dict[str, tuple[Lock, int]] = {}

    @contextmanager
    def session_operation(self, session_id: str) -> Iterator[None]:
        with self._locks_guard:
            current = self._session_locks.get(session_id)
            gate, users = current if current else (Lock(), 0)
            self._session_locks[session_id] = gate, users + 1
        try:
            with gate:
                yield
        finally:
            with self._locks_guard:
                _, users = self._session_locks[session_id]
                if users == 1:
                    del self._session_locks[session_id]
                else:
                    self._session_locks[session_id] = gate, users - 1

    def require_ready(self) -> None:
        if self.store is None or not config.DEEPSEEK_API_KEY:
            raise ChatError("service_not_ready", "服务尚未就绪")

    def inspect_image(self, session_id: str, owner_id: str, image: str,
                      content: str) -> tuple[str, vision.Extraction]:
        with self.session_operation(session_id):
            try:
                mime, data = vision.decode_image(image)
            except ValueError as exc:
                raise ChatError("invalid_image", str(exc)) from exc
            image_id = uuid4().hex
            self.storage.save_image(session_id, owner_id, image_id, mime, data, content)
            try:
                draft = vision.extract_circuit(image, content)
            except (APIError, RuntimeError) as exc:
                self.storage.save_image_result(session_id, owner_id, {
                    "role": "assistant", "kind": "image_error", "image_id": image_id,
                    "content": "电路图识别失败。请重新发送图片。",
                })
                log_event(logging.WARNING, "image_failed", error_type=type(exc).__name__)
                raise ChatError("upstream_error", "电路图识别失败，请重试") from exc
            draft = vision.review_circuit(image, content, draft)
            issues = "\n".join(
                f"- {'需确认' if item['影响解题'] else '留意'}：{item['内容']}（{item['原因']}）"
                for item in draft.uncertainties
            )
            description = draft.text + (f"\n\n**待核对的细节**\n\n{issues}" if issues else "")
            self.storage.save_image_result(session_id, owner_id, {
                "role": "assistant", "kind": "image_description", "image_id": image_id,
                "content": description, "confirmed": False,
            })
            log_event(logging.INFO, "image_extracted",
                      requires_confirmation=draft.requires_confirmation)
            return image_id, draft

    def send_message(self, session_id: str, owner_id: str, content: str,
                     image_id: str | None, *, on_delta: Callable[[str], None] | None = None,
                     before_commit: Callable[[], None] | None = None) -> dict:
        with self.session_operation(session_id):
            explicit_image = image_id is not None
            title, history, image_turns, image_id, ambiguous, image_context = self.storage.load_for_reply(
                session_id, owner_id, image_id,
            )
            if ambiguous:
                raise ChatError("image_selection_required", "请在要继续做的图片下点击「使用这张图」")
            session = Session(history=history)
            original_content = content
            display_content = original_content.strip()
            if image_id:
                description = image_turns.get("image_description")
                if description is None or description[1] or "image" not in image_turns:
                    raise ChatError("image_confirmation_unavailable", "这条识别描述已确认或不可用")
                critical = next((line.removeprefix("- 需确认：")
                                 for line in description[0].splitlines()
                                 if line.startswith("- 需确认：")), None)
                if critical and not explicit_image:
                    raise ChatError("image_confirmation_unavailable", f"请核对后使用这张图：{critical}")
                prompt = image_turns["image"][0].strip() or "请分析这道电路题"
                content = f"学生问题：{prompt}\n电路图识别描述：\n{description[0]}"
                if display_content:
                    content += f"\n学生补充或更正（以此为准）：\n{original_content}"
            first_turn = not session.context()
            previous_question = history[-2]["content"] if len(history) >= 2 else ""
            previous_clarification = ""
            if history:
                last_paragraph = history[-1]["content"].rsplit("\n\n", 1)[-1]
                if last_paragraph.startswith(CLARIFICATION_PREFIX):
                    previous_clarification = last_paragraph
            self.require_ready()
            stream_options = {"on_delta": on_delta} if on_delta is not None else {}
            records = self.storage.learning_records(owner_id)
            if records:
                stream_options["learning_records"] = records
            try:
                if image_context and re.search(
                    r"都做|都解|继续|接着|上[面一]|刚才|这(?:张图|道题|个题|几题)|那(?:张图|道题|几题)|图[中里上]"
                    r"|第\s*[一二三四五六七八九十\d]+\s*[题小]|(?:做|解|分析|题号)\s*\d+\s*[.．\-－–]\s*\d+",
                    content,
                ):
                    result = pipeline.run(content, self.store, session=session, image_context=image_context,
                                          **stream_options)
                else:
                    result = pipeline.run(content, self.store, session=session, **stream_options)
            except ContextBudgetExceeded:
                raise
            except (APIError, RuntimeError) as exc:
                log_event(logging.WARNING, "answer_failed", error_type=type(exc).__name__)
                raise ChatError("upstream_error", "助教暂时无法回答，请重试") from exc
            if not isinstance(result["answer"], str) or not result["answer"].strip():
                raise ChatError("upstream_error", "助教暂时无法回答")
            if title is None:
                first_question, first_answer = session.context()[:2] if not first_turn else (
                    {"content": content}, {"content": result["answer"]},
                )
                title = _generate_title(first_question["content"], first_answer["content"])
            user_turn, assistant_turn = session.context()[-2:]
            capture = capture_learning(original_content, records, previous_question, previous_clarification)
            if len(capture.clarify_ids) >= 2:
                names = [record["title"] or "讲解偏好" for record in records
                         if record["id"] in capture.clarify_ids]
                clarification = "\n\n" + CLARIFICATION_PREFIX + "、".join(f"「{name}」" for name in names) + "。"
                result["answer"] += clarification
                assistant_turn = {**assistant_turn, "content": result["answer"]}
                if on_delta is not None:
                    on_delta(clarification)
            if image_id:
                user_turn = {**user_turn, "image_id": image_id,
                             "display_content": display_content or "确认描述并提问"}
            if before_commit is not None:
                before_commit()
            with timed_stage("persist_turn"):
                self.storage.commit_turn(
                    session_id, owner_id, [user_turn, assistant_turn], image_id=image_id, title=title,
                )
            if capture.changes:
                try:
                    self.storage.apply_learning_changes(session_id, owner_id, capture.changes, records)
                except (SQLiteError, AccountUnavailable, SessionNotFound) as exc:
                    log_event(logging.WARNING, "learning_save_failed", error_type=type(exc).__name__)
            return {**result, "title": title, "image_id": image_id}
