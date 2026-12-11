"""将模型正文增量交给调用方，并确认模型完整结束。"""

from collections.abc import Callable

from aurora.diagnostics import log_timing


def collect_answer(stream, on_delta: Callable[[str], None], *, started: float | None = None) -> str:
    """收集流式正文，遇到截断或断流时放弃本轮。"""
    parts = []
    finished = False
    with stream:
        for chunk in stream:
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            if choice.delta.content:
                if not parts and started is not None:
                    log_timing("model_first_text", started)
                parts.append(choice.delta.content)
                on_delta(choice.delta.content)
            if choice.finish_reason is not None:
                finished = choice.finish_reason == "stop"
    if not finished:
        raise RuntimeError("模型未完成流式回答")
    return "".join(parts)
