"""Pipeline 编排集成测试：五分支统一返回、异常传播、零外部调用与临时 Session。"""

import copy
import json

import pytest

from aurora import agent, pipeline, rewrite, router
from aurora.chunker import Chunk
from aurora.session import Session
from aurora.vector_store import SearchResult

QUESTION = "反相比例电路 R1=10k，Rf=100k，ui=-3V，求 uo"


@pytest.mark.parametrize(("question", "expression", "expected"), [
    ("7-15 对称晶体管差分对，每侧 r_be=5kΩ，基极串联 R_B=2kΩ，"
     "β=100，发射极间电位器为 0.5kΩ 且滑臂居中，求差模输入电阻。",
     "2*(5+2+101*0.25)", "64.5"),
    ("7-14 晶体管差分对，尾电流 2mA，集电极电阻 5kΩ，"
     "分析差模输出波形并求忽略饱和时的极限幅值。", "2*5", "10"),
], ids=["7-15-input-resistance", "7-14-waveform-limit"])
def test_pip_int_006__differential_pair_uses_general_calculator(
    monkeypatch, scripted_client_factory, response_factory, message_factory,
    tool_call_factory, question, expression, expected,
):
    """PIP-INT-006：按 Router 返回的通用分析标签实际执行计算并写回。"""
    fake = scripted_client_factory([
        response_factory(message_factory(tool_calls=[tool_call_factory(
            "route_circuit", '{"circuit_type":"concept","intent":"analyze","confidence":0.95}',
        )])),
        response_factory(message_factory(tool_calls=[tool_call_factory(
            "calculate_expression", json.dumps({"expr": expression}), call_id="calc",
        )])),
        response_factory(message_factory(content="分析完成")),
    ])
    for module in (router, agent):
        monkeypatch.setattr(module, "get_client", lambda: fake)
    session = Session()
    result = pipeline.run(question, session=session)
    assert result["circuit_type"] == "concept"
    assert result["intent"] == "analyze"
    assert result["hits"] == []
    assert result["trace"][0]["warning"] is None
    assert fake.calls[0]["messages"][-1]["content"] == question
    assert fake.calls[1]["messages"][0]["content"] == pipeline.GENERAL_ANALYSIS_PROMPT
    assert fake.calls[1]["messages"][-1]["content"] == question
    assert fake.last_call["messages"][-1] == {
        "role": "tool", "tool_call_id": "calc", "content": expected,
    }
    assert session.context() == [
        {"role": "user", "content": question}, {"role": "assistant", "content": "分析完成"},
    ]
    fake.assert_exhausted()


def _route_info(circuit_type):
    return {
        "circuit_type": circuit_type,
        "confidence": 0.9,
        "reason": f"{circuit_type}-reason",
    }


def _fake_hits():
    chunk = Chunk(text="运放遵循虚短与虚断。", source="synthetic-opamp.md", heading="集成运放")
    return [SearchResult(chunk=chunk, score=0.9)]


@pytest.mark.parametrize(("circuit_type", "expression", "expected"), [
    ("feedback", "1/0.02", "50"),
    ("feedback", None, None),
    ("power", "12-0.7", "11.3"),
    ("concept", "2*5", "10"),
], ids=["feedback-calculation", "feedback-judgment", "power-calculation", "concept-calculation"])
def test_pip_int_007__analysis_uses_references_and_optional_calculator(
    monkeypatch, scripted_client_factory, response_factory, message_factory,
    tool_call_factory, circuit_type, expression, expected,
):
    question = "那这道题呢？"
    standalone = "分析当前电路"
    session = Session()
    session.add_turn("请看当前电路", "请说明要分析的量")
    history = copy.deepcopy(session.context())
    hits = _fake_hits()
    store = [object()]
    responses = []
    if expression is not None:
        responses.append(response_factory(message_factory(tool_calls=[tool_call_factory(
            "calculate_expression", json.dumps({"expr": expression}), call_id="calc",
        )])))
    responses.append(response_factory(message_factory(content="分析完成")))
    fake = scripted_client_factory(responses)
    monkeypatch.setattr(agent, "get_client", lambda: fake)
    monkeypatch.setattr(pipeline, "rewrite_question", lambda question, history: standalone)
    monkeypatch.setattr(pipeline, "route", lambda query: {
        **_route_info(circuit_type), "intent": "analyze",
    })

    retrieval_calls = []

    def fake_retrieve(index, query, top_k):
        retrieval_calls.append((index, query, top_k))
        return hits

    monkeypatch.setattr(pipeline, "retrieve", fake_retrieve)
    result = pipeline.run(question, store, top_k=2, session=session)

    assert retrieval_calls == [(store, standalone, 2)]
    assert result["hits"] is hits
    assert result["trace"] == ([] if expression is None else [{
        "tool": "calculate_expression", "arguments": {"expr": expression},
        "result": expected, "warning": None,
    }])
    prompt = fake.calls[0]["messages"][0]["content"]
    topic_rule = pipeline.ANALYSIS_TOPIC_RULES.get(circuit_type)
    assert prompt == (
        pipeline.GENERAL_ANALYSIS_PROMPT + "\n" + topic_rule
        if topic_rule else pipeline.GENERAL_ANALYSIS_PROMPT
    )
    assert fake.calls[0]["messages"][1:-1] == history
    assert fake.calls[0]["messages"][-1]["content"] == (
        "【参考资料】\n【课件片段 1】（来源：synthetic-opamp.md）\n"
        "运放遵循虚短与虚断。\n\n【学生问题】\n" + question
    )
    assert fake.calls[0]["tools"] == agent.TOOLS
    if expression is not None:
        assert fake.last_call["messages"][-1] == {
            "role": "tool", "tool_call_id": "calc", "content": expected,
        }
    assert session.context() == history + [
        {"role": "user", "content": question},
        {"role": "assistant", "content": "分析完成"},
    ]
    fake.assert_exhausted()


@pytest.mark.parametrize(
    ("circuit_type", "expected_prompt"),
    [
        ("opamp", None),
        ("feedback", pipeline.FEEDBACK_PROMPT),
        ("power", pipeline.POWER_PROMPT),
        ("concept", None),
        ("fallback", None),
    ],
    ids=["opamp", "feedback", "power", "concept", "fallback"],
)
def test_pip_int_001__five_branches_share_schema_and_writeback(
    monkeypatch, circuit_type, expected_prompt
):
    """PIP-INT-001：五分支返回七字段；trace/hits 不同时非 None；Session 写回原话与最终答案。"""
    session = Session()
    store = object()
    route_calls = []
    agent_calls = []
    rag_calls = []
    agent_trace = [
        {
            "tool": "calculate_expression",
            "arguments": {"expr": "-(100/10)*(-3)"},
            "result": "30",
            "warning": "钳位在 +15V",
        }
    ]
    hits = _fake_hits()

    def fake_route(question):
        route_calls.append(question)
        return _route_info(circuit_type)

    def fake_agent(question, validators=None, history=None):
        agent_calls.append(
            {"question": question, "validators": validators, "history": copy.deepcopy(history)}
        )
        return "opamp-answer", agent_trace

    def fake_rag(question, store, top_k=3, history=None, system_prompt=None, query=None):
        rag_calls.append(
            {
                "question": question,
                "store": store,
                "top_k": top_k,
                "history": copy.deepcopy(history),
                "system_prompt": system_prompt,
                "query": query,
            }
        )
        return "rag-answer", hits

    monkeypatch.setattr(pipeline, "route", fake_route)
    monkeypatch.setattr(pipeline, "run_agent", fake_agent)
    monkeypatch.setattr(pipeline, "ask_rag", fake_rag)

    result = pipeline.run(QUESTION, store, top_k=5, session=session)

    assert set(result) == {
        "circuit_type",
        "confidence",
        "reason",
        "standalone",
        "answer",
        "trace",
        "hits",
    }
    assert result["circuit_type"] == circuit_type
    assert isinstance(result["confidence"], float)
    assert isinstance(result["reason"], str) and result["reason"]
    assert result["standalone"] == QUESTION
    assert isinstance(result["answer"], str) and result["answer"]
    assert not (result["trace"] is not None and result["hits"] is not None)
    assert route_calls == [QUESTION]

    if circuit_type == "opamp":
        assert len(agent_calls) == 1
        assert agent_calls[0]["question"] == QUESTION
        assert agent_calls[0]["validators"] is pipeline.OPAMP_VALIDATORS
        assert agent_calls[0]["history"] == []
        assert rag_calls == []
        assert result["trace"] == agent_trace
        assert result["hits"] is None
        assert result["answer"] == "opamp-answer"
    elif circuit_type == "fallback":
        assert agent_calls == []
        assert rag_calls == []
        assert result["trace"] is None
        assert result["hits"] is None
        assert QUESTION in result["answer"]
    else:
        assert agent_calls == []
        assert len(rag_calls) == 1
        assert rag_calls[0]["question"] == QUESTION
        assert rag_calls[0]["store"] is store
        assert rag_calls[0]["top_k"] == 5
        assert rag_calls[0]["history"] == []
        assert rag_calls[0]["query"] == QUESTION
        assert rag_calls[0]["system_prompt"] == expected_prompt
        assert result["hits"] is hits
        assert result["trace"] is None
        assert result["answer"] == "rag-answer"

    assert session.context() == [
        {"role": "user", "content": QUESTION},
        {"role": "assistant", "content": result["answer"]},
    ]
    assert len(session) == 2


@pytest.mark.parametrize(
    ("circuit_type", "failing", "message"),
    [
        ("concept", "route", "Router 服务不可用"),
        ("opamp", "agent", "Agent 服务不可用"),
        ("concept", "rag", "RAG 服务不可用"),
    ],
    ids=["router-error", "agent-error", "rag-error"],
)
def test_pip_int_002__downstream_error_propagates_without_writeback(
    monkeypatch, circuit_type, failing, message
):
    """PIP-INT-002①②③：route/run_agent/ask_rag 异常向上传播，Session 长度保持 0。"""
    session = Session()

    def fail(*args, **kwargs):
        raise RuntimeError(message)

    def unexpected(*args, **kwargs):
        raise AssertionError("该分支不应被调用")

    if failing == "route":
        monkeypatch.setattr(pipeline, "route", fail)
        monkeypatch.setattr(pipeline, "run_agent", unexpected)
        monkeypatch.setattr(pipeline, "ask_rag", unexpected)
    else:
        monkeypatch.setattr(pipeline, "route", lambda question: _route_info(circuit_type))
        if failing == "agent":
            monkeypatch.setattr(pipeline, "run_agent", fail)
            monkeypatch.setattr(pipeline, "ask_rag", unexpected)
        else:
            monkeypatch.setattr(pipeline, "run_agent", unexpected)
            monkeypatch.setattr(pipeline, "ask_rag", fail)

    with pytest.raises(RuntimeError, match=message):
        pipeline.run(QUESTION, object(), session=session)

    assert len(session) == 0
    assert session.context() == []


def test_pip_int_002__rewrite_error_falls_back_to_original_question(monkeypatch):
    """PIP-INT-002④：改写异常在 rewrite 内部回退原问题，Pipeline 继续执行并正常写回。"""
    session = Session()
    session.add_turn("上一轮问题", "上一轮回答")
    route_calls = []

    def failing_get_client():
        raise RuntimeError("改写服务不可用")

    monkeypatch.setattr(rewrite, "get_client", failing_get_client)
    monkeypatch.setattr(
        pipeline,
        "route",
        lambda question: route_calls.append(question) or _route_info("concept"),
    )
    monkeypatch.setattr(
        pipeline, "ask_rag", lambda *args, **kwargs: ("概念回答", [])
    )

    result = pipeline.run("那 R1 换成 20k 呢", object(), session=session)

    assert route_calls == ["那 R1 换成 20k 呢"]
    assert result["standalone"] == "那 R1 换成 20k 呢"
    assert result["answer"] == "概念回答"
    assert len(session) == 4
    assert session.context()[2:] == [
        {"role": "user", "content": "那 R1 换成 20k 呢"},
        {"role": "assistant", "content": "概念回答"},
    ]


def test_pip_int_003__fallback_makes_no_downstream_calls(monkeypatch):
    """PIP-INT-003：fallback 分支不调用 run_agent/ask_rag，trace 与 hits 均为 None。"""
    session = Session()

    def forbidden(*args, **kwargs):
        raise AssertionError("fallback 不应调用下游能力")

    monkeypatch.setattr(pipeline, "route", lambda question: _route_info("fallback"))
    monkeypatch.setattr(pipeline, "run_agent", forbidden)
    monkeypatch.setattr(pipeline, "ask_rag", forbidden)

    result = pipeline.run("用 Python 写快排", object(), session=session)

    assert result["trace"] is None
    assert result["hits"] is None
    assert "用 Python 写快排" in result["answer"]
    assert len(session) == 2
    assert session.context()[0] == {"role": "user", "content": "用 Python 写快排"}


def test_pip_int_004__temporary_sessions_do_not_leak_between_calls(monkeypatch):
    """PIP-INT-004：不传 session 的连续两次调用各自从空历史开始，互不共享状态。"""
    captured_histories = []

    monkeypatch.setattr(pipeline, "route", lambda question: _route_info("concept"))

    def fake_rag(question, store, top_k=3, history=None, system_prompt=None, query=None):
        captured_histories.append(copy.deepcopy(history))
        return f"回答-{question}", []

    monkeypatch.setattr(pipeline, "ask_rag", fake_rag)

    first = pipeline.run("第一问", object())
    second = pipeline.run("第二问", object())

    assert captured_histories == [[], []]
    assert captured_histories[0] is not captured_histories[1]
    assert first["answer"] == "回答-第一问"
    assert second["answer"] == "回答-第二问"


def test_pip_int_005__max_rounds_exhaustion_does_not_write_history(
    monkeypatch,
    scripted_client_factory,
    response_factory,
    message_factory,
    tool_call_factory,
):
    """PIP-INT-005：§13-3 已定案——轮数耗尽抛 RuntimeError，Session 长度不变。

    """
    session = Session()
    monkeypatch.setattr(pipeline, "route", lambda question: _route_info("opamp"))
    responses = [
        response_factory(
            message_factory(
                tool_calls=[
                    tool_call_factory(
                        "calculate_expression", '{"expr":"1"}', call_id=f"call-{index}"
                    )
                ]
            ),
            finish_reason="tool_calls",
        )
        for index in range(5)
    ]
    fake = scripted_client_factory(responses)
    monkeypatch.setattr(agent, "get_client", lambda: fake)

    with pytest.raises(RuntimeError, match="最大工具调用轮数"):
        pipeline.run(QUESTION, object(), session=session)

    assert len(session) == 0
    assert fake.call_count == 5
    fake.assert_exhausted()
