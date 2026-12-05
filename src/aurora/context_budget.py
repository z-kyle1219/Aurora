"""Pipeline 文本模型请求的输入预算。"""

import json

MAX_INPUT_BYTES = 48 * 1024
MAX_HISTORY_TURNS = 6
MAX_OUTPUT_TOKENS = 4096


class ContextBudgetExceeded(RuntimeError):
    """本轮必要内容已超出输入预算。"""


def _size(value: object) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def fit_history(
    messages: list[dict], history: list[dict] | None = None, *, tools: list[dict] | None = None,
    max_turns: int = MAX_HISTORY_TURNS,
) -> list[dict]:
    """在 system 后插入预算内最近的完整问答，保留本轮消息原样。"""
    remaining = MAX_INPUT_BYTES - _size(messages)
    if tools is not None:
        remaining -= _size(tools)
    if remaining < 0:
        raise ContextBudgetExceeded("本轮内容超过上下文预算，请缩短或拆分问题。")

    history = history or []
    start = len(history)
    for _ in range(max_turns):
        if start < 2:
            break
        user, assistant = history[start - 2:start]
        if user["role"] != "user" or assistant["role"] != "assistant":
            break
        # 默认 JSON 列表分隔符的两个字节也包含在这里。
        remaining -= _size([user, assistant])
        if remaining < 0:
            break
        start -= 2
    return [*messages[:1], *history[start:], *messages[1:]]
