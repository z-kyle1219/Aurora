"""服务端请求日志及请求上下文。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter
import json
import logging

request_id: ContextVar[str] = ContextVar("request_id", default="-")
logger = logging.getLogger("uvicorn.error.aurora")


def log_timing(stage: str, started: float, status: str = "ok") -> None:
    """记录阶段耗时，沿用当前请求 ID。"""
    log_event(logging.INFO, "chat_timing", stage=stage, status=status,
              elapsed_ms=round((perf_counter() - started) * 1000, 2))


@contextmanager
def timed_stage(stage: str) -> Iterator[None]:
    """记录阶段成功或异常退出的耗时。"""
    started = perf_counter()
    status = "error"
    try:
        yield
        status = "ok"
    finally:
        log_timing(stage, started, status)


def log_event(level: int, event: str, **fields: object) -> None:
    """使用 Uvicorn 的日志级别输出结构化诊断字段。"""
    if logger.isEnabledFor(level):
        logger.log(level, "%s", json.dumps(
            {"event": event, "request_id": request_id.get(), **fields}, ensure_ascii=False,
        ))
