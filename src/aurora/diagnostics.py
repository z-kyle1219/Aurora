"""服务端请求日志及请求上下文。"""

from contextvars import ContextVar
import json
import logging

request_id: ContextVar[str] = ContextVar("request_id", default="-")
logger = logging.getLogger("uvicorn.error.aurora")


def log_event(level: int, event: str, **fields: object) -> None:
    """使用 Uvicorn 的日志级别输出结构化诊断字段。"""
    if logger.isEnabledFor(level):
        logger.log(level, "%s", json.dumps(
            {"event": event, "request_id": request_id.get(), **fields}, ensure_ascii=False,
        ))
