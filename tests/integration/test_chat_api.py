"""本机聊天 HTTP 契约与 SQLite 集成测试。"""

import json
import logging
import base64
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import numpy as np
import pytest
from anyio.from_thread import start_blocking_portal
from fastapi.testclient import TestClient

from aurora import agent, api, config, pipeline, rag, rewrite, router, vision
from aurora.chat_storage import connect
from aurora.learning_capture import LearningCapture, LearningChange, LearningManagement, capture_learning
from aurora.learning_profile import LearningRecord
from aurora.vector_store import VectorStore


IMAGE = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nexample").decode("ascii")


@pytest.fixture(autouse=True)
def isolate_learning_capture(monkeypatch):
    monkeypatch.setattr("aurora.chat_service.capture_learning", lambda *_: LearningCapture())


def test_api_int_021__manage_learning(tmp_path, monkeypatch, http_request):
    database = tmp_path / "chat.sqlite3"
    app = api.create_app(database, None, owner_id="a")
    other = api.create_app(database, None, owner_id="b")
    endpoint = "/api/v1/learning"
    initial = LearningRecord(kind="skill", title="负反馈", topic="负反馈", status="待入门")
    _, record = http_request(app, "POST", endpoint, initial.model_dump(mode="json"))

    def capture(content, records, previous_question, previous_clarification, *, manage):
        assert manage and records == [record]
        if content == "我的进度如何？":
            return LearningManagement(answer=records[0]["status"])
        if content == "出错":
            return LearningCapture()
        return LearningManagement(answer="收到", changes=[LearningChange(
            record=initial.model_copy(update={"status": "练习中"}), evidence=content,
            target_id=record["id"], correction=True,
        )])

    monkeypatch.setattr(api, "capture_learning", capture)
    assert http_request(app, "POST", endpoint + "/manage", {"content": "我的进度如何？"}) == (
        200, {"answer": "待入门", "updated": 0},
    )
    assert http_request(app, "POST", endpoint + "/manage", {"content": "出错"})[0] == 502
    assert http_request(app, "POST", endpoint + "/manage", {"content": "更新为练习中"}) == (
        200, {"answer": "收到", "updated": 1},
    )
    updated, = http_request(app, "GET", endpoint)[1]["records"]
    assert (updated["id"], updated["status"], updated["origin"]) == (record["id"], "练习中", "management")
    assert http_request(other, "GET", endpoint)[1]["records"] == []


def test_api_int_020__captures_learning_and_applies_corrections(
    tmp_path, monkeypatch, http_request,
):
    from types import SimpleNamespace

    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr("aurora.chat_service._generate_title", lambda *_: "复习")
    monkeypatch.setattr("aurora.chat_service.capture_learning", capture_learning)

    def answer(question, store, *, session, **kwargs):
        session.add_turn(question, "答复")
        return {"answer": "答复", "circuit_type": "concept", "hits": []}

    monkeypatch.setattr(pipeline, "run", answer)
    session_id = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{session_id}/messages"
    endpoint = "/api/v1/learning"
    proposals = iter([
        {"changes": [
            {"record": {"kind": "skill", "title": "输出摆幅", "topic": "运放输出摆幅", "status": "待入门"},
             "evidence": "摆幅零基础"},
            {"record": {"kind": "goal", "title": "准备期末", "topic": "运放", "status": "进行中"},
             "evidence": "准备期末"},
            {"record": {"kind": "task", "title": "习题三", "topic": "削顶", "status": "进行中",
                        "detail": "已算出增益", "next_step": "判断削顶"}, "evidence": "继续习题三"},
            {"record": {"kind": "preference", "detail": "先看例题"}, "evidence": "以后先看例题"},
        ]},
        {"clarify_ids": ["skill", "task"]},
        {"changes": [
            {"record": {"kind": "skill", "title": "频率响应", "topic": "频率响应", "status": "待入门"},
             "evidence": "零基础指频率响应", "target_id": "skill", "correction": True},
        ]},
        {"changes": [
            {"record": {"kind": "skill", "title": "频率响应", "topic": "频率响应", "status": "待入门"},
             "evidence": "零基础指频率响应"},
        ]},
        None,
        None,
    ])
    captured = []
    ids = {}

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def with_options(self, *, max_retries):
            assert max_retries == 0
            return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.create)))

        def create(self, *, messages, response_format, **kwargs):
            assert response_format == {"type": "json_object"}
            captured.append(json.loads(messages[-1]["content"]))
            proposal = next(proposals)
            if proposal is None:
                raise RuntimeError("offline failure")
            if "clarify_ids" in proposal:
                proposal["clarify_ids"] = [ids[kind] for kind in proposal["clarify_ids"]]
            for change in proposal.get("changes", []):
                if "target_id" in change:
                    change["target_id"] = ids[change["target_id"]]
            return SimpleNamespace(choices=[SimpleNamespace(
                finish_reason="stop", message=SimpleNamespace(content=json.dumps(proposal)),
            )])

    monkeypatch.setattr(config, "get_client", Client)

    def send(question):
        status, reply = http_request(app, "POST", path, {"content": question})
        assert status == 200
        assert captured[-1]["question"] == question
        return reply["content"]

    def records():
        return {item["kind"]: item for item in http_request(app, "GET", endpoint)[1]["records"]}

    send("摆幅零基础，准备期末，继续习题三，以后先看例题")
    initial = records()
    assert initial.keys() == {"skill", "goal", "task", "preference"}
    ids.update({kind: record["id"] for kind, record in initial.items()})
    assert initial["skill"]["evidence"] == "摆幅零基础"
    assert initial["task"]["source_session_id"] == session_id
    assert "你想更正哪条学习记录" in send("刚才那条记错了")
    assert records() == initial
    send("更正输出摆幅那条，零基础指频率响应")
    corrected = records()["skill"]
    assert (corrected["topic"], corrected["id"], corrected["origin"]) == ("频率响应", ids["skill"], "correction")
    assert http_request(app, "DELETE", f"{endpoint}/{ids['skill']}")[0] == 204
    send("这题怎么做？")
    assert "skill" not in records()
    assert send("谢谢") == "答复"
    send("啥是负反馈电路我0基础")
    skill = records()["skill"]
    assert (skill["topic"], skill["status"], skill["evidence"]) == (
        "负反馈电路", "待入门", "啥是负反馈电路我0基础",
    )
    assert len(captured) == 6


@pytest.mark.parametrize(("intent", "finish_reason"), [
    ("explain", "stop"), ("locate", "stop"), ("explain", "length"), ("explain", None),
])
def test_api_int_018__streams_before_completion_and_commits_only_complete_answers(
    intent, finish_reason, tmp_path, http_request, monkeypatch, tiny_vector_data, scripted_client_factory,
    caplog,
):
    from types import SimpleNamespace

    database = tmp_path / "chat.sqlite3"
    vectors, chunks = tiny_vector_data
    app = api.create_app(database, VectorStore(chunks, vectors))
    session = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{session}/messages"
    first_sent = Event()
    expected_saved_count = 0
    monkeypatch.setattr(pipeline, "route", lambda _: {"circuit_type": "concept", "intent": intent})
    monkeypatch.setattr(rag, "encode_query", lambda _: np.asarray([1.0, 0.0], dtype="float32"))

    class ModelStream:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def __iter__(self):
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content="第一段"), finish_reason=None,
            )])
            assert first_sent.wait(2), "上游结束前，HTTP 层应已发出正文"
            with sqlite3.connect(database) as db:
                assert db.execute("SELECT count(*) FROM messages").fetchone() == (expected_saved_count,)
            if finish_reason is not None:
                yield SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content="第二段"), finish_reason=finish_reason,
                )])

    fake = scripted_client_factory([ModelStream()] * (2 if intent == "locate" else 1))
    monkeypatch.setattr(pipeline, "get_client", lambda: fake)
    monkeypatch.setattr(rag, "get_client", lambda: fake)

    async def observe_stream(scope, receive, send):
        async def observe(message):
            await send(message)
            if message["type"] == "http.response.body" and b'"type": "delta"' in message.get("body", b""):
                first_sent.set()

        await app(scope, receive, observe)

    with caplog.at_level("INFO", logger="uvicorn.error.aurora"):
        response = http_request(observe_stream, "POST", path + "/stream", {"content": "请作答"}, raw=True)
    timings = [json.loads(record.getMessage()) for record in caplog.records
               if record.name == "uvicorn.error.aurora" and '"chat_timing"' in record.getMessage()]
    assert all(event["request_id"] == response.headers["x-request-id"] for event in timings)
    stages = ["rewrite", "route"]
    if intent == "locate":
        stages += ["build_keyword_index", "retrieve"]
    stages.append("model_first_text")
    if finish_reason == "stop":
        stages.append("persist_turn")
    assert [event["stage"] for event in timings] == stages
    assert response.status_code == 200
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["content-type"].startswith("text/event-stream")
    assert fake.last_call["stream"] is True
    packets = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line]
    assert packets[0] == {"type": "delta", "text": "第一段"}
    saved = http_request(app, "GET", path)[1]["messages"]
    if finish_reason == "stop":
        assert packets[1] == {"type": "delta", "text": "第二段"}
        assert packets[2]["type"] == "done"
        assert packets[2]["reply"]["content"] == "第一段第二段"
        assert bool(packets[2]["reply"]["retrieval_sources"]) == (intent == "locate")
        assert saved == [{"role": "user", "content": "请作答"},
                         {"role": "assistant", "content": "第一段第二段"}]
    else:
        assert packets[-1]["type"] == "error"
        assert packets[-1]["error"]["code"] == "upstream_error"
        assert saved == []

    if intent == "locate":
        expected_saved_count = 2
        monkeypatch.setattr(pipeline, "rewrite_question", lambda question, history: question)
        first_sent.clear()
        caplog.clear()
        with caplog.at_level("INFO", logger="uvicorn.error.aurora"):
            warm = http_request(observe_stream, "POST", path + "/stream", {"content": "请继续"}, raw=True)
        assert '"type": "done"' in warm.text
        assert warm.headers["x-request-id"] != response.headers["x-request-id"]
        warm_timings = [json.loads(record.getMessage()) for record in caplog.records
                        if record.name == "uvicorn.error.aurora" and '"chat_timing"' in record.getMessage()]
        assert all(event["request_id"] == warm.headers["x-request-id"] for event in warm_timings)
        assert [event["stage"] for event in warm_timings] == [
            "rewrite", "route", "retrieve", "model_first_text", "persist_turn",
        ]
    fake.assert_exhausted()


def test_api_int_011__account_login_and_session_isolation(tmp_path, http_request):
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore(), owner_id=None)
    sessions = "/api/v1/sessions"
    auth = "/api/v1/auth"
    # 重定向用相对地址，带前缀部署（/aurora/）时也落在同前缀的登录页
    unauth = http_request(app, "GET", "/", raw=True)
    assert unauth.history[0].headers["location"] == "login"
    assert str(unauth.url.path) == "/login"
    assert http_request(app, "GET", sessions) == (
        401, {"error": {"code": "authentication_required", "message": "请先登录"}},
    )
    alice = {"nickname": "测试甲", "password": "test-password"}
    response = http_request(app, "POST", f"{auth}/register", alice, raw=True)
    assert response.status_code == 201
    assert "httponly" in response.headers["set-cookie"].lower()
    cookie = response.headers["set-cookie"].split(";", 1)[0]
    assert http_request(app, "POST", f"{auth}/register", alice)[0] == 409
    sid = http_request(app, "POST", sessions, cookie=cookie)[1]["session_id"]
    other = http_request(app, "POST", f"{auth}/register",
                         {**alice, "nickname": "测试乙"}, raw=True)
    other_cookie = other.headers["set-cookie"].split(";", 1)[0]
    path = f"{sessions}/{sid}"
    assert http_request(app, "GET", sessions, cookie=other_cookie) == (200, {"sessions": []})
    assert http_request(app, "GET", f"{path}/messages", cookie=other_cookie)[0] == 404
    assert http_request(app, "DELETE", path, cookie=other_cookie)[0] == 404
    assert http_request(app, "POST", f"{auth}/logout", cookie=cookie)[0] == 204
    assert http_request(app, "GET", sessions, cookie=cookie)[0] == 401
    for credentials in ({**alice, "nickname": "未注册"}, {**alice, "password": "wrong"}):
        assert http_request(app, "POST", f"{auth}/login", credentials) == (
            401, {"error": {"code": "invalid_credentials", "message": "昵称或密码错误"}},
        )
    for action in ("register", "login"):
        assert http_request(app, "POST", f"{auth}/{action}", {"nickname": "测试甲"}) == (
            422, {"error": {"code": "invalid_credentials", "message": "请输入有效的昵称和密码"}},
        )
    response = http_request(app, "POST", f"{auth}/login", alice, raw=True)
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].split(";", 1)[0]
    assert http_request(app, "GET", f"{path}/messages", cookie=cookie) == (200, {"messages": []})


def test_api_int_012__account_deletion_preserves_rows_and_revokes_logins(tmp_path, monkeypatch, http_request):
    database = tmp_path / "chat.sqlite3"
    app = api.create_app(database, VectorStore(), owner_id=None)
    auth = "/api/v1/auth"
    credentials = {"nickname": "测试甲", "password": "test-password"}

    def cookie_for(action, body):
        response = http_request(app, "POST", f"{auth}/{action}", body, raw=True)
        assert response.status_code == (201 if action == "register" else 200)
        return response.headers["set-cookie"].split(";", 1)[0]

    cookie = cookie_for("register", credentials)
    second_cookie = cookie_for("login", credentials)
    other_cookie = cookie_for("register", {**credentials, "nickname": "测试乙"})
    sid = http_request(app, "POST", "/api/v1/sessions", cookie=cookie)[1]["session_id"]
    path = f"/api/v1/sessions/{sid}"
    monkeypatch.setattr(vision, "extract_circuit",
                        lambda image, question: vision.Extraction("反相放大器", [], False))
    assert http_request(app, "POST", f"{path}/images", {"image": IMAGE}, cookie=cookie)[0] == 200
    assert http_request(app, "POST", f"{auth}/delete/verify", {"password": credentials["password"]})[0] == 401
    assert http_request(app, "POST", f"{auth}/delete/verify", {"password": "wrong"}, cookie=cookie)[0] == 403
    assert http_request(app, "POST", f"{auth}/delete/verify",
                        {"password": credentials["password"]}, cookie=cookie)[0] == 204
    assert http_request(app, "POST", f"{auth}/delete", {"password": "wrong"}, cookie=cookie)[0] == 403
    assert http_request(app, "GET", f"{path}/messages", cookie=second_cookie)[0] == 200
    response = http_request(app, "POST", f"{auth}/delete", {"password": credentials["password"]},
                            cookie=cookie, raw=True)
    assert response.status_code == 204
    assert "Max-Age=0" in response.headers["set-cookie"]
    for revoked in (cookie, second_cookie):
        assert http_request(app, "GET", f"{path}/messages", cookie=revoked)[0] == 401
    assert http_request(app, "POST", f"{auth}/login", credentials)[0] == 401
    assert http_request(app, "POST", "/api/v1/sessions", cookie=other_cookie)[0] == 201

    with connect(database) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        deleted_at = db.execute("SELECT deleted_at FROM accounts WHERE nickname = '测试甲'").fetchone()[0]
        assert deleted_at is not None
        assert db.execute("SELECT deleted_at FROM sessions WHERE id = ?", (sid,)).fetchone() == (deleted_at,)
        assert db.execute("SELECT deleted_at FROM messages WHERE session_id = ?", (sid,)).fetchall() == [
            (deleted_at,), (deleted_at,),
        ]
        assert db.execute("SELECT deleted_at, data FROM attachments WHERE session_id = ?", (sid,)).fetchone() == (
            deleted_at, base64.b64decode(IMAGE.split(",", 1)[1]),
        )
        assert db.execute("SELECT COUNT(*) FROM logins WHERE deleted_at = ?", (deleted_at,)).fetchone() == (2,)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO logins (token_hash, account_id, expires_at) VALUES ('bad', 'missing', 0)")
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("DELETE FROM sessions WHERE id = ?", (sid,))


def test_api_int_009__request_id_links_agent_failure_trace(
    tmp_path, monkeypatch, http_request, caplog,
    scripted_client_factory, response_factory, message_factory, tool_call_factory,
):
    """API-INT-009：轮数耗尽保留诊断记录，失败轮次不写入历史。"""
    caplog.set_level(logging.DEBUG, logger="uvicorn.error.aurora")
    fake = scripted_client_factory([
        response_factory(message_factory(tool_calls=[
            tool_call_factory("calculate_expression", '{"expr":"2+2"}', call_id=f"call-{i}")
        ]), finish_reason="tool_calls")
        for i in range(5)
    ])
    monkeypatch.setattr(agent, "get_client", lambda: fake)
    monkeypatch.setattr(pipeline, "route", lambda _: {"circuit_type": "opamp", "intent": "analyze"})
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    sid = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{sid}/messages"
    response = http_request(app, "POST", path, {"content": "测试电路"}, raw=True)
    assert response.status_code == 502
    identifier = response.headers["X-Request-ID"]
    events = {}
    for record in caplog.records:
        if record.name == "uvicorn.error.aurora":
            event = json.loads(record.getMessage())
            if event["request_id"] == identifier:
                events[event["event"]] = event
    assert events["pipeline_branch"]["branch"] == "agent"
    assert events["agent_failed"]["reason"] == "max_rounds_exhausted"
    steps = events["agent_failure_trace"]["tools"]
    assert [step["round"] for step in steps] == [1, 2, 3, 4, 5]
    assert steps[-1]["result"] == "4"
    assert events["http_request"]["status"] == 502
    assert all("测试电路" not in record.getMessage() for record in caplog.records)
    assert http_request(app, "GET", path) == (200, {"messages": []})
    fake.assert_exhausted()


@pytest.fixture(scope="module")
def http_request():
    # Windows 在初始化事件循环时建立内部唤醒通道，先于函数级网络防线完成。
    with start_blocking_portal() as portal:
        def request(app, method, path, body=None, *, raw=False, base_url="http://127.0.0.1",
                    root_path="", **headers):
            client = TestClient(app, base_url=base_url, root_path=root_path, raise_server_exceptions=False)
            client.portal = portal
            try:
                response = client.request(method, path, json=body, headers=headers)
            finally:
                client.close()
            if raw:
                return response
            return response.status_code, response.json() if response.content else None

        yield request


def test_api_int_001__rounds_survive_restart(
    http_request,
    tmp_path, monkeypatch, tiny_vector_data, scripted_client_factory,
    response_factory, message_factory, tool_call_factory,
):
    """API-INT-001：真实 Pipeline 和数据库保留两轮文字历史。"""
    request = http_request
    db = tmp_path / "chat.sqlite3"
    vectors, chunks = tiny_vector_data
    store = VectorStore(chunks, vectors)
    classification = response_factory(message_factory(tool_calls=[tool_call_factory(
        "route_circuit", '{"circuit_type":"concept","confidence":0.9,"reason":"概念"}',
    )]))
    rewrite_response = response_factory(message_factory(content="续问的独立问题"))
    fake = scripted_client_factory([
        classification, response_factory(message_factory(content="第一轮答案")),
        rewrite_response, classification, response_factory(message_factory(content="第二轮答案")),
    ])
    for module in (router, rag, rewrite):
        monkeypatch.setattr(module, "get_client", lambda: fake)
    queries = []

    def encode(query):
        queries.append(query)
        return np.asarray([1.0, 0.0], dtype="float32")

    monkeypatch.setattr(rag, "encode_query", encode)
    app = api.create_app(db, store)
    status, created = request(app, "POST", "/api/v1/sessions")
    assert status == 201
    path = f"/api/v1/sessions/{created['session_id']}"
    assert request(app, "GET", f"{path}/messages") == (200, {"messages": []})
    status, result = request(app, "POST", f"{path}/messages", {"content": " 第一问 "})
    assert status == 200
    assert result == {
        "role": "assistant", "content": "第一轮答案", "circuit_type": "concept", "title": None,
        "retrieval_sources": [
            {"source": hit.chunk.source, "heading": hit.chunk.heading or None}
            for hit in store.search(np.asarray([1.0, 0.0], dtype="float32"))
        ],
    }
    app = api.create_app(db, store)
    assert request(app, "GET", "/api/v1/sessions") == (200, {"sessions": [
        {**created, "title": None, "pinned": False},
    ]})
    assert request(app, "POST", f"{path}/messages", {"content": "为什么？"})[0] == 200
    assert queries == [" 第一问 ", "续问的独立问题"]
    assert fake.last_call["messages"][1:3] == [
        {"role": "user", "content": " 第一问 "},
        {"role": "assistant", "content": "第一轮答案"},
    ]
    assert request(app, "GET", f"{path}/messages") == (200, {"messages": [
        {"role": "user", "content": " 第一问 "},
        {"role": "assistant", "content": "第一轮答案"},
        {"role": "user", "content": "为什么？"},
        {"role": "assistant", "content": "第二轮答案"},
    ]})
    assert request(app, "DELETE", path) == (204, None)
    assert request(app, "GET", f"{path}/messages")[0] == 404
    assert request(app, "POST", f"{path}/messages", {"content": "已删除"})[0] == 404
    fake.assert_exhausted()


def test_api_int_002__failed_requests_leave_history_unchanged(tmp_path, monkeypatch, http_request):
    """API-INT-002：请求校验、上游和数据库失败均不留下半轮。"""
    request = http_request
    db = tmp_path / "chat.sqlite3"
    unavailable = api.create_app(db, None)
    created = request(unavailable, "POST", "/api/v1/sessions")[1]
    path = f"/api/v1/sessions/{created['session_id']}/messages"
    assert request(unavailable, "GET", "/health")[0] == 200
    assert request(unavailable, "GET", "/ready")[0] == 503
    assert request(unavailable, "POST", path, {"content": "问题"})[0] == 503
    app = api.create_app(db, VectorStore())
    assert request(app, "GET", "/ready")[0] == 200
    for body in ({}, {"content": True}, {"content": "  "}):
        assert request(app, "POST", path, body)[0] == 422
    assert request(app, "POST", path, {"content": "问题"}, Origin="http://other.test")[0] == 403
    assert request(app, "GET", "/api/v1/sessions", Host="other.test")[0] == 403

    def fail(*args, **kwargs):
        raise RuntimeError("模型无有效回答")

    monkeypatch.setattr(router, "get_client", fail)
    assert request(app, "POST", path, {"content": "问题"})[0] == 502
    monkeypatch.setattr(pipeline, "route", lambda _: {"circuit_type": "concept"})
    monkeypatch.setattr(rag, "encode_query", lambda _: np.asarray([1.0, 0.0], dtype="float32"))
    request_body = {"content": "问题"}
    assert request(app, "POST", path, request_body)[0] == 200
    before = request(app, "GET", path)
    assert len(before[1]["messages"]) == 2
    assert "课件库还是空的" in before[1]["messages"][-1]["content"]
    monkeypatch.setattr(pipeline, "rewrite_question", lambda question, history: question)
    with sqlite3.connect(db) as connection:
        connection.execute(
            "CREATE TRIGGER reject_update BEFORE UPDATE ON sessions "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )
    assert request(app, "POST", path, request_body)[0] == 500
    assert request(app, "GET", path) == before


def test_api_int_003__owners_cannot_access_each_others_sessions(tmp_path, http_request):
    """API-INT-003：持久会话列表、读取、发送和删除均按所有者隔离。"""
    request = http_request
    db = tmp_path / "chat.sqlite3"
    a = api.create_app(db, None, owner_id="a")
    b = api.create_app(db, None, owner_id="b")
    created = request(a, "POST", "/api/v1/sessions")[1]
    path = f"/api/v1/sessions/{created['session_id']}"
    assert request(b, "GET", "/api/v1/sessions") == (200, {"sessions": []})
    assert request(b, "GET", f"{path}/messages")[0] == 404
    assert request(b, "POST", f"{path}/messages", {"content": "问题"})[0] == 404
    assert request(b, "DELETE", path)[0] == 404
    assert request(a, "GET", f"{path}/messages") == (200, {"messages": []})


def test_api_int_019__learning_records_across_sessions(
    tmp_path, monkeypatch, http_request, tiny_vector_data,
):
    database = tmp_path / "chat.sqlite3"
    vectors, chunks = tiny_vector_data
    store = VectorStore(chunks, vectors)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "offline")
    monkeypatch.setattr("aurora.chat_service._generate_title", lambda *_: "运放复练")
    monkeypatch.setattr(pipeline, "rewrite_question", lambda question, history: question)
    monkeypatch.setattr(pipeline, "route", lambda _: {"circuit_type": router.TYPE_OPAMP})
    calls = []

    def answer(question, **kwargs):
        calls.append(question)
        return "请分析这个波形。", []

    monkeypatch.setattr(pipeline, "run_agent", answer)

    def new_chat(app):
        session = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
        path = f"/api/v1/sessions/{session}/messages"

        def send(content):
            status, reply = http_request(app, "POST", path, {"content": content})
            assert status == 200, reply
            return reply["content"]

        return send

    endpoint = "/api/v1/learning"
    app = api.create_app(database, store, owner_id="a")
    with connect(database) as db:
        db.execute("CREATE TABLE learning_profiles (owner_id TEXT PRIMARY KEY, swing_state TEXT)")
        db.execute("INSERT INTO learning_profiles VALUES ('a', '待复练')")
    app = api.create_app(database, store, owner_id="a")
    skill = http_request(app, "GET", endpoint)[1]["records"][0]
    assert skill["status"] == "待复练"
    topic = "运放输出摆幅"
    for data in (
        {"kind": "goal", "title": "解释实验削顶", "status": "进行中", "topic": topic},
        {"kind": "task", "title": "反相放大实验", "status": "进行中", "topic": topic,
         "detail": "已接线", "next_step": "测量摆幅"},
        {"kind": "preference", "presentation": "图或波形优先"},
    ):
        assert http_request(app, "POST", endpoint, data)[0] == 201
    assert http_request(app, "POST", endpoint, {"kind": "skill", "status": "未知"})[0] == 422
    new_chat(app)
    assert calls == []
    app = api.create_app(database, store, owner_id="a")
    send = new_chat(app)
    other_app = api.create_app(database, store, owner_id="b")
    other = new_chat(other_app)
    question = "反相运放的输出波形为什么削顶？"
    assert len(http_request(app, "GET", endpoint)[1]["records"]) == 4
    assert http_request(other_app, "GET", endpoint)[1]["records"] == []
    skill_path = f"{endpoint}/{skill['id']}"
    assert http_request(other_app, "DELETE", skill_path)[0] == 404
    send(question)
    assert calls[-1].startswith(question)
    for value in ("先提示学生估算理想输出", "解释实验削顶", "测量摆幅", "图或波形优先"):
        assert value in calls[-1]
    other(question)
    assert calls[-1] == question
    send("如何计算反相运放的闭环增益？")
    assert "图或波形优先" in calls[-1]
    assert "运放输出摆幅" not in calls[-1]
    update = {key: value for key, value in skill.items() if key not in {"id", "updated_at"}}
    update["status"] = "已掌握"
    assert http_request(other_app, "PUT", skill_path, update)[0] == 404
    assert http_request(app, "PUT", skill_path, update)[0] == 200
    send(question)
    assert "请学生独立判断" in calls[-1]
    assert http_request(app, "DELETE", skill_path)[0] == 204
    send(question)
    assert "请学生独立判断" not in calls[-1]
    assert "测量摆幅" in calls[-1]


def test_api_int_004__overlapping_requests_keep_both_turns(tmp_path, monkeypatch, http_request):
    """API-INT-004：第二个请求读到第一轮已提交的历史。"""
    request = http_request
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    created = request(app, "POST", "/api/v1/sessions")[1]
    path = f"/api/v1/sessions/{created['session_id']}/messages"
    first_entered, second_sent = Event(), Event()
    seen = {}

    def answer(question, store, *, session):
        seen[question] = list(session.context())
        if question == "第一问":
            first_entered.set()
            assert second_sent.wait(5)
        session.add_turn(question, "回答")
        return {"answer": "回答", "circuit_type": "concept", "hits": []}

    def send_second():
        second_sent.set()
        return request(app, "POST", path, {"content": "第二问"})

    monkeypatch.setattr(pipeline, "run", answer)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request, app, "POST", path, {"content": "第一问"})
        assert first_entered.wait(5)
        second = pool.submit(send_second)
        assert first.result(timeout=10)[0] == second.result(timeout=10)[0] == 200
    assert seen == {"第一问": [], "第二问": [
        {"role": "user", "content": "第一问"}, {"role": "assistant", "content": "回答"},
    ]}
    assert len(request(app, "GET", path)[1]["messages"]) == 4


def test_api_int_010__other_sessions_progress_during_generation(tmp_path, monkeypatch, http_request):
    request = http_request
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    sessions = "/api/v1/sessions"
    first_id = request(app, "POST", sessions)[1]["session_id"]
    first_path = f"{sessions}/{first_id}/messages"
    entered, release = Event(), Event()

    def answer(question, store, *, session):
        assert session.context() == []
        if question == "A":
            entered.set()
            assert release.wait(10)
        session.add_turn(question, f"回答 {question}")
        return {"answer": f"回答 {question}", "circuit_type": "concept", "hits": []}

    def use_second_session():
        assert request(app, "GET", first_path) == (200, {"messages": []})
        status, created = request(app, "POST", sessions)
        assert status == 201
        path = f"{sessions}/{created['session_id']}/messages"
        assert request(app, "POST", path, {"content": "B"})[0] == 200
        return path

    monkeypatch.setattr(pipeline, "run", answer)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request, app, "POST", first_path, {"content": "A"})
        try:
            assert entered.wait(5)
            second_path = pool.submit(use_second_session).result(timeout=5)
            assert not first.done()
        finally:
            release.set()
        assert first.result(timeout=5)[0] == 200
    for path, question in [(first_path, "A"), (second_path, "B")]:
        assert request(app, "GET", path) == (200, {"messages": [
            {"role": "user", "content": question},
            {"role": "assistant", "content": f"回答 {question}"},
        ]})


def test_api_int_005__serves_chat_page_and_assets(tmp_path, http_request):
    """API-INT-005：根路由与聊天页面静态资源可访问。"""
    app = api.create_app(tmp_path / "chat.sqlite3", None)

    page = http_request(app, "GET", "/", raw=True)
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    # 资源用相对地址引用，页面挂在根路径或子路径（/aurora/）下都能取到
    assert 'href="assets/chat.css"' in page.text
    assert 'src="assets/chat.js"' in page.text

    script = http_request(app, "GET", "/assets/chat.js", raw=True)
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    assert "function renderMarkdown(text)" in script.text
    assert "body.append(renderMarkdown(content))" in script.text

    stylesheet = http_request(app, "GET", "/assets/chat.css", raw=True)
    assert stylesheet.status_code == 200
    assert stylesheet.headers["content-type"].startswith("text/css")
    assert ".message-body blockquote" in stylesheet.text
    assert ".message-body pre code" in stylesheet.text


def test_api_int_006__session_title_survives_restart(
    tmp_path, monkeypatch, http_request, scripted_client_factory, response_factory, message_factory,
):
    db = tmp_path / "chat.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, owner_id TEXT, history TEXT)")
        connection.execute("INSERT INTO sessions VALUES ('legacy', 'dev-user', '[]')")
        connection.execute("INSERT INTO sessions VALUES ('legacy-image', 'dev-user', ?)", (json.dumps([
            {"role": "user", "kind": "image", "image_id": "old", "image": IMAGE, "content": "求增益"},
            {"role": "assistant", "kind": "image_description", "image_id": "old",
             "content": "反相放大器", "confirmed": True},
        ]),))
    fake = scripted_client_factory([response_factory(message_factory(content="「反相放大器增益」"))])

    from contextlib import nullcontext
    from types import SimpleNamespace

    def configure_title_client(**options):
        assert options == {"max_retries": 0}
        return fake

    monkeypatch.setattr(config, "get_client", lambda: nullcontext(
        SimpleNamespace(with_options=configure_title_client),
    ))

    def answer(question, store, *, session):
        session.add_turn(question, "由电阻比决定。")
        return {"answer": "由电阻比决定。", "circuit_type": "concept", "hits": []}

    monkeypatch.setattr(pipeline, "run", answer)
    store = VectorStore()
    app = api.create_app(db, store)
    sessions = "/api/v1/sessions"
    path = f"{sessions}/legacy/messages"
    question = "反相比例电路的增益怎么算？"
    status, reply = http_request(app, "POST", path, {"content": question})
    assert status == 200 and reply["title"] == "反相放大器增益"
    app = api.create_app(db, store)
    assert http_request(app, "GET", sessions) == (200, {"sessions": [
        {"session_id": "legacy-image", "title": None, "pinned": False},
        {"session_id": "legacy", "title": "反相放大器增益", "pinned": False},
    ]})
    migrated = http_request(app, "GET", f"{sessions}/legacy-image/messages")[1]["messages"]
    assert [turn["kind"] for turn in migrated] == ["image", "image_description"]
    assert migrated[1]["confirmed"] is True
    assert http_request(app, "GET", migrated[0]["image"], raw=True).content == base64.b64decode(
        IMAGE.split(",", 1)[1],
    )
    assert http_request(app, "POST", path, {"content": "举例"})[1]["title"] == reply["title"]
    assert fake.last_call["messages"][0]["role"] == "system"
    assert json.loads(fake.last_call["messages"][1]["content"]) == {
        "question": question, "answer": "由电阻比决定。",
    }
    assert fake.last_call["timeout"] == 3.0
    fake.assert_exhausted()


def test_api_int_007__image_description_survives_restart(
    tmp_path, monkeypatch, http_request, scripted_client_factory, response_factory, message_factory,
):
    """API-INT-007：图片校验、视觉请求与原图及识别消息恢复。"""
    fake = scripted_client_factory([response_factory(message_factory(content=json.dumps({
        "题干": "求输出电压uo_1", "元件参数": ["R1=10kΩ"],
        "连接关系": "运放输入端连接看不清", "电源极性": "±15V",
        "不确定项": [{"内容": "反相输入端连接", "原因": "线条遮挡", "影响解题": True}],
    }, ensure_ascii=False)))])
    monkeypatch.setenv("VISION_API_KEY", "dummy")
    monkeypatch.setenv("VISION_MODEL", "vision-test")
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    monkeypatch.setattr(vision, "OpenAI", lambda **kwargs: fake)
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    session_id = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{session_id}"
    assert http_request(app, "POST", f"{path}/images", {"image": "data:image/png;base64,abcd"})[0] == 422
    assert fake.call_count == 0
    started, release = Event(), Event()
    extract = vision.extract_circuit

    def delayed_extract(image, question):
        started.set()
        assert release.wait(5)
        return extract(image, question)

    monkeypatch.setattr(vision, "extract_circuit", delayed_extract)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(http_request, app, "POST", f"{path}/images",
                                  {"image": IMAGE, "content": "怎么算？"})
        try:
            assert started.wait(5)
            uploading = http_request(app, "GET", f"{path}/messages")[1]["messages"]
            assert len(uploading) == 1
            original = http_request(app, "GET", uploading[0]["image"], raw=True)
            assert original.status_code == 200
            assert original.headers["content-type"] == "image/png"
            assert original.content == base64.b64decode(IMAGE.split(",", 1)[1])
            other = api.create_app(tmp_path / "chat.sqlite3", VectorStore(), owner_id="other")
            assert http_request(other, "GET", uploading[0]["image"])[0] == 404
            assert http_request(app, "POST", "/api/v1/sessions")[0] == 201
        finally:
            release.set()
        status, draft = pending.result(timeout=5)
    assert status == 200
    assert draft["requires_confirmation"] is True
    assert "R1=10kΩ" in draft["text"]
    assert "输出电压$uo_{1}$" in draft["text"]
    assert fake.last_call["model"] == "vision-test"
    assert fake.last_call["messages"][1]["content"][1]["image_url"]["url"] == IMAGE
    restored = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    saved = http_request(restored, "GET", f"{path}/messages")[1]["messages"]
    assert saved[0]["image"] == f"{path}/images/{draft['image_id']}"
    assert http_request(restored, "GET", saved[0]["image"], raw=True).content == original.content
    assert saved[0]["content"] == "怎么算？"
    assert saved[1]["image_id"] == draft["image_id"]
    assert saved[1]["confirmed"] is False
    assert "R1=10kΩ" in saved[1]["content"]
    fake.assert_exhausted()

    def fail_extraction(image, question):
        raise RuntimeError("invalid vision response")

    monkeypatch.setattr(vision, "extract_circuit", fail_extraction)
    assert http_request(app, "POST", f"{path}/images", {"image": IMAGE})[0] == 502
    failed = http_request(restored, "GET", f"{path}/messages")[1]["messages"][-2:]
    assert http_request(restored, "GET", failed[0]["image"], raw=True).content == original.content
    assert failed[1]["kind"] == "image_error"
    assert http_request(restored, "DELETE", path)[0] == 204
    with sqlite3.connect(tmp_path / "chat.sqlite3") as connection:
        assert connection.execute("SELECT COUNT(deleted_at), COUNT(*) FROM attachments").fetchone() == (2, 2)
        assert connection.execute("SELECT COUNT(deleted_at), COUNT(*) FROM messages").fetchone() == (4, 4)


def test_api_int_008__confirmed_draft_uses_text_pipeline(tmp_path, monkeypatch, http_request):
    """API-INT-008：确认后的描述沿原文字链路成对写回。"""
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    session_id = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{session_id}"
    seen = []

    def answer(question, store, *, session):
        seen.append((question, session.context().copy()))
        session.add_turn(question, "计算结果")
        return {"answer": "计算结果", "circuit_type": "opamp", "hits": []}

    monkeypatch.setattr(pipeline, "run", answer)
    monkeypatch.setattr(vision, "extract_circuit",
                        lambda image, question: vision.Extraction("连接关系：R1 接反相端", [], False))
    status, draft = http_request(app, "POST", f"{path}/images", {"image": IMAGE, "content": "求输出"})
    assert status == 200 and not seen
    correction = "更正：R1 接同相端"
    body = {"content": correction, "image_id": draft["image_id"]}
    assert http_request(app, "POST", f"{path}/messages", body)[0] == 200
    content = "学生问题：求输出\n电路图识别描述：\n连接关系：R1 接反相端\n学生补充或更正（以此为准）：\n" + correction
    assert seen == [(content, [])]
    saved = http_request(app, "GET", f"{path}/messages")[1]["messages"]
    assert saved[1]["confirmed"] is True
    assert saved[2:] == [
        {"role": "user", "content": content, "display_content": correction},
        {"role": "assistant", "content": "计算结果"},
    ]
    assert http_request(app, "POST", f"{path}/messages", body)[0] == 409


def test_api_int_015__followup_binds_pending_image(tmp_path, monkeypatch, http_request):
    app = api.create_app(tmp_path / "chat.sqlite3", VectorStore())
    session_id = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{session_id}"
    seen = []

    def answer(question, store, *, session, image_context=""):
        seen.append((question, session.context().copy()))
        if image_context:
            assert "R1 接反相端" in image_context
        session.add_turn(question, "计算结果")
        return {"answer": "计算结果", "circuit_type": "opamp", "hits": []}

    monkeypatch.setattr(pipeline, "run", answer)
    monkeypatch.setattr(vision, "extract_circuit",
                        lambda image, question: vision.Extraction("R1 接反相端", [], False))
    text = {"content": "继续做这个题"}
    first = http_request(app, "POST", f"{path}/images", {"image": IMAGE})[1]["image_id"]
    status, reply = http_request(app, "POST", f"{path}/messages", text)
    assert status == 200 and reply["image_id"] == first
    assert "R1 接反相端" in seen[0][0] and seen[0][1] == []
    second = http_request(app, "POST", f"{path}/images", {"image": IMAGE})[1]["image_id"]
    http_request(app, "POST", f"{path}/images", {"image": IMAGE})
    status, error = http_request(app, "POST", f"{path}/messages", text)
    assert status == 409 and error["error"]["code"] == "image_selection_required"
    assert len(seen) == 1
    assert http_request(app, "POST", f"{path}/messages", {**text, "image_id": second})[0] == 200
    assert http_request(app, "POST", f"{path}/messages", text)[0] == 200
    assert seen[-1][0] == text["content"]
    assert seen[-1][1][-2]["content"] == seen[-2][0]
    monkeypatch.setattr(vision, "extract_circuit", lambda *_: vision.Extraction(
        "R2 数值模糊", [{"内容": "R2", "原因": "模糊", "影响解题": True}], True,
    ))
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    http_request(app, "POST", f"{path}/images", {"image": IMAGE})
    status, error = http_request(app, "POST", f"{path}/messages", text)
    assert status == 409 and "R2" in error["error"]["message"]


def test_api_int_017__legacy_image_survives_rewrite_window(
    tmp_path, monkeypatch, http_request, scripted_client_factory, response_factory, message_factory,
):
    database = tmp_path / "chat.sqlite3"
    app = api.create_app(database, VectorStore())
    session_id = http_request(app, "POST", "/api/v1/sessions")[1]["session_id"]
    path = f"/api/v1/sessions/{session_id}"
    description = "题干：" + "题面文字" * 1000 + "\n7-15：求输出，R1 接反相端"
    monkeypatch.setattr(vision, "extract_circuit", lambda *_: vision.Extraction(description, [], False))
    image_id = http_request(app, "POST", f"{path}/images", {"image": IMAGE})[1]["image_id"]
    correction = "R1 接同相端"
    monkeypatch.setattr(pipeline, "route", lambda _: {"circuit_type": "concept", "intent": "analyze"})
    monkeypatch.setattr(pipeline, "run_agent", lambda *args, **kwargs: ("计算结果", []))
    fake = scripted_client_factory([response_factory(message_factory(content="解答图中第 7-15 题"))] * 7)
    monkeypatch.setattr(rewrite, "get_client", lambda: fake)
    assert http_request(app, "POST", f"{path}/messages", {"content": correction, "image_id": image_id})[0] == 200
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT attachment_id FROM messages WHERE kind = 'text' AND role = 'user'").fetchone() == (image_id,)
        db.execute("UPDATE messages SET attachment_id = NULL WHERE kind = 'text'")
    for index in range(6):
        assert http_request(app, "POST", f"{path}/messages", {"content": f"普通问题 {index}"})[0] == 200
    app = api.create_app(database, VectorStore())
    seen = []

    def route(question):
        seen.append(question)
        return {"circuit_type": "concept", "intent": "analyze"}

    def answer(question, **kwargs):
        seen.append(question)
        return "第 7-15 题计算结果", []

    monkeypatch.setattr(pipeline, "route", route)
    monkeypatch.setattr(pipeline, "run_agent", answer)
    question = "做 7.13 到 7.15 的内容"
    assert http_request(app, "POST", f"{path}/messages", {"content": question})[0] == 200
    rewrite_messages = fake.last_call["messages"]
    assert len(rewrite_messages) == 14 and all(description not in msg["content"] for msg in rewrite_messages[:-1])
    assert len(seen) == 2
    for value in [rewrite_messages[-1]["content"], *seen]:
        assert description in value and correction in value and question in value
    saved = http_request(app, "GET", f"{path}/messages")[1]["messages"]
    assert saved[-2] == {"role": "user", "content": question}
    fake.assert_exhausted()


def test_api_int_016__kimi_reviews_only_critical_doubts(
    monkeypatch, scripted_client_factory, response_factory, message_factory, caplog,
):
    from contextlib import nullcontext
    import logging
    from types import SimpleNamespace
    from openai import AuthenticationError
    from tests.conftest import ScriptStep

    fields = {"题干": "求输出", "元件参数": "R1 为 10 kΩ", "连接关系": "R1 接反相端", "电源极性": "双电源"}
    issue = {"内容": "R1", "原因": "标注模糊", "影响解题": True}

    def response(fields, issues):
        return response_factory(message_factory(content=json.dumps({**fields, "不确定项": issues})))

    primary = scripted_client_factory([response(fields, [issue]), response(fields, [])])
    reviewer = scripted_client_factory([
        response(fields, []), response({**fields, "元件参数": "R1 为 100 kΩ"}, []),
        response_factory(message_factory(content="无效输出")),
        ScriptStep(exception=AuthenticationError(
            "test error", response=SimpleNamespace(status_code=401, request=object(), headers={}),
            body=None,
        )),
    ])
    monkeypatch.setenv("VISION_API_KEY", "primary-test")
    monkeypatch.setenv("VISION_MODEL", "primary-test-model")
    monkeypatch.setenv("KIMI_API_KEY", "kimi-test")
    monkeypatch.setenv("KIMI_VISION_MODEL", "kimi-test-model")
    monkeypatch.setattr(vision, "OpenAI",
                        lambda **kwargs: nullcontext(reviewer) if kwargs["api_key"] == "kimi-test" else primary)
    draft = vision.extract_circuit(IMAGE, "求输出")
    clean = vision.extract_circuit(IMAGE, "求输出")
    caplog.set_level(logging.INFO, logger="uvicorn.error.aurora")
    assert vision.review_circuit(IMAGE, "求输出", clean) is clean
    assert not reviewer.calls
    agreed = vision.review_circuit(IMAGE, "求输出", draft)
    assert not agreed.requires_confirmation and agreed.uncertainties == []
    assert vision.review_circuit(IMAGE, "求输出", draft) is draft
    assert vision.review_circuit(IMAGE, "求输出", draft) is draft
    assert vision.review_circuit(IMAGE, "求输出", draft) is draft
    monkeypatch.delenv("KIMI_API_KEY")
    assert vision.review_circuit(IMAGE, "求输出", draft) is draft
    events = [json.loads(record.message) for record in caplog.records]
    assert [event["reason"] for event in events if event["event"] == "kimi_review_skipped"] == [
        "no_critical_issues", "missing_api_key",
    ]
    assert [event["text_matches"] for event in events if event["event"] == "kimi_review_completed"] == [
        True, False,
    ]
    assert [(event["reason"], event["http_status"]) for event in events
            if event["event"] == "kimi_review_failed"] == [("invalid_response", None), ("api_error", 401)]
    assert len(reviewer.calls) == 4
    assert all(call["temperature"] == 0.6 for call in reviewer.calls)
    assert all(call["temperature"] == 0 for call in primary.calls)
    assert all(call["model"] == "kimi-test-model" and call["messages"] == primary.calls[0]["messages"]
               for call in reviewer.calls)
    primary.assert_exhausted()
    reviewer.assert_exhausted()


def test_api_int_014__reverse_proxy_prefix_and_origin(tmp_path, http_request, monkeypatch):
    app = api.create_app(tmp_path / "chat.sqlite3", None)
    proxy = {"base_url": "https://aurora.example.com", "root_path": "/aurora"}
    status, body = http_request(app, "GET", "/aurora/", **proxy)
    assert status == 403
    assert body["error"]["code"] == "local_access_only"

    monkeypatch.setattr(api, "_ALLOWED_HOSTS", {"aurora.example.com"})
    allowed = http_request(app, "GET", "/aurora/", raw=True, **proxy)
    assert allowed.status_code == 200
    assert allowed.headers["content-type"].startswith("text/html")

    for origin in ("https://other.example.com", "http://aurora.example.com"):
        assert http_request(app, "POST", "/aurora/api/v1/sessions", origin=origin, **proxy)[0] == 403

    same_origin = {"origin": proxy["base_url"], **proxy}
    status, session = http_request(app, "POST", "/aurora/api/v1/sessions", **same_origin)
    assert status == 201
    path = f"/aurora/api/v1/sessions/{session['session_id']}"
    assert http_request(app, "POST", f"{path}/images", **same_origin)[0] == 422
    monkeypatch.setattr(vision, "extract_circuit", lambda *_: vision.Extraction("识别结果", [], False))
    status, draft = http_request(app, "POST", f"{path}/images", {"image": IMAGE}, **same_origin)
    assert status == 200
    status, history = http_request(app, "GET", f"{path}/messages", **proxy)
    assert status == 200
    image_url = history["messages"][0]["image"]
    assert image_url == f"{path}/images/{draft['image_id']}"
    assert http_request(app, "GET", image_url, raw=True, **proxy).content == base64.b64decode(IMAGE.split(",", 1)[1])
