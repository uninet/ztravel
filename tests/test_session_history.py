from __future__ import annotations

import json
import uuid
from pathlib import Path

import zstandard

from app.services.session_store import delete_session, get_history, list_sessions
from .conftest import auth_headers


def write_session(root: Path, session_id: str, events: list[dict]) -> None:
    path = root / "travel" / "sessions" / "workspace" / session_id / "session.v3.jsonl.zstd"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(json.dumps(item, ensure_ascii=False) for item in events)
    with path.open("wb") as raw:
        with zstandard.ZstdCompressor().stream_writer(raw) as writer:
            writer.write(content.encode("utf-8"))


def test_list_and_get_session_history(settings):
    session_id = str(uuid.uuid4())
    assistant_json = json.dumps({
        "assistant_message": "这是行程。",
        "phase": "delivered",
        "roadbook_markdown": "## 行程 Overview\n\n| Day 1 | 京都 | 伏见稻荷 |",
        "warnings": ["确认开放时间"],
    }, ensure_ascii=False)
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145015425},
        {"type": "turn/start", "time": 1792145015430, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145015431, "data": {
            "source": {"kind": "user"},
            "content": [{"type": "text", "text": "帮我规划行程"}],
        }},
        {"type": "assistant/message", "time": 1792145015432, "data": {
            "message": {"content": [{"type": "text", "text": assistant_json}]},
        }},
        {"type": "turn/end", "time": 1792145015433, "data": {"turn": 1, "reason": {"kind": "completed"}}},
    ])

    sessions = list_sessions(settings, "travel")
    assert len(sessions) == 1
    assert sessions[0]["session_id"] == session_id
    assert sessions[0]["turn_count"] == 1

    history = get_history(settings, "travel", session_id)
    assert history["title"] == "帮我规划行程"
    assert history["turns"][0]["user_message"] == "帮我规划行程"
    assert history["turns"][0]["message"] == "这是行程。"
    assert history["turns"][0]["roadbook_markdown"].startswith("## 行程 Overview")
    assert history["turns"][0]["roadbook"]["overview"][0]["region"] == "京都"


def test_invalid_namespace_is_rejected(settings):
    import pytest
    from app.services.session_store import list_sessions

    with pytest.raises(ValueError):
        list_sessions(settings, "bad")


def test_title_skips_dated_context_prefix(settings):
    session_id = str(uuid.uuid4())
    dated_message = (
        "[今日日期：2026-10-17。进行联网检索、核验开放时间/门票/预约/演出时间等"
        "实时信息时，请使用当前年份，不要使用过时的历史年份。]\n\n"
        "越南胡志明 3 天 2 晚行程，第一次去 适合团建的"
    )
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145015425},
        {"type": "turn/start", "time": 1792145015430, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145015431, "data": {
            "source": {"kind": "user"},
            "content": [{"type": "text", "text": dated_message}],
        }},
        {"type": "assistant/message", "time": 1792145015432, "data": {
            "message": {"content": [{"type": "text", "text": "{\"assistant_message\":\"ok\",\"phase\":\"delivered\",\"roadbook_markdown\":null,\"warnings\":[]}"}]},
        }},
        {"type": "turn/end", "time": 1792145015433, "data": {"turn": 1, "reason": {"kind": "completed"}}},
    ])

    history = get_history(settings, "travel", session_id)
    assert history["title"] == "越南胡志明 3 天 2 晚行程，第一次去 适合团建的"
    assert "今日日期" not in history["title"]
    assert history["turns"][0]["user_message"] == "越南胡志明 3 天 2 晚行程，第一次去 适合团建的"


def test_history_filters_internal_correction_turns(settings):
    session_id = str(uuid.uuid4())

    def turn(n, user_text, assistant_text):
        return [
            {"type": "turn/start", "time": 1792145000000 + n, "data": {"turn": n}},
            {"type": "user/message", "time": 1792145000001 + n, "data": {
                "source": {"kind": "user"},
                "content": [{"type": "text", "text": user_text}],
            }},
            {"type": "assistant/message", "time": 1792145000002 + n, "data": {
                "message": {"content": [{"type": "text", "text": assistant_text}]},
            }},
            {"type": "turn/end", "time": 1792145000003 + n, "data": {"turn": n, "reason": {"kind": "completed"}}},
        ]

    def envelope(msg):
        return json.dumps({
            "assistant_message": msg,
            "phase": "delivered",
            "roadbook_markdown": None,
            "warnings": [],
        }, ensure_ascii=False)

    correction = (
        "The previous final response was not valid for this API. phase must be ... "
        "Return only a valid JSON object with keys assistant_message, phase, roadbook_markdown, "
        "roadbook_markdown, and warnings."
    )

    events = [{"type": "session", "id": session_id, "createdAt": 1792145000000}]
    events += turn(1, "帮我规划成都", envelope("成都行程"))
    events += turn(2, correction, envelope("成都行程（修正）"))
    events += turn(3, "调整一下，去掉团建", envelope("成都纯逛吃行程"))
    write_session(settings.dsh_home, session_id, events)

    sessions = list_sessions(settings, "travel")
    assert sessions[0]["turn_count"] == 2

    history = get_history(settings, "travel", session_id)
    turns = history["turns"]
    assert [t["turn"] for t in turns] == [1, 2]
    assert turns[0]["user_message"] == "帮我规划成都"
    assert turns[1]["user_message"] == "调整一下，去掉团建"
    assert all("not valid for this API" not in (t["user_message"] or "") for t in turns)


def test_delete_session_removes_files(settings):
    session_id = str(uuid.uuid4())
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145015425},
    ])
    # Also create a workspace dir the way the harness would.
    workspace = settings.dsh_workspace / "travel" / session_id
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "note.txt").write_text("x", encoding="utf-8")

    assert get_history(settings, "travel", session_id) is not None
    assert delete_session(settings, "travel", session_id) is True

    import pytest
    from app.services.session_store import list_sessions as _ls

    with pytest.raises(FileNotFoundError):
        get_history(settings, "travel", session_id)
    assert not workspace.exists()


def test_delete_session_missing_returns_false(settings):
    assert delete_session(settings, "travel", str(uuid.uuid4())) is False


def test_delete_session_endpoint(client):
    import uuid as _uuid

    session_id = str(_uuid.uuid4())
    write_session(client.manager.settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145015425},
        {"type": "turn/start", "time": 1792145015430, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145015431, "data": {
            "source": {"kind": "user"},
            "content": [{"type": "text", "text": "帮我规划成都"}],
        }},
        {"type": "assistant/message", "time": 1792145015432, "data": {
            "message": {"content": [{"type": "text", "text": "{\"assistant_message\":\"ok\",\"phase\":\"delivered\",\"roadbook_markdown\":null,\"warnings\":[]}"}]},
        }},
        {"type": "turn/end", "time": 1792145015433, "data": {"turn": 1, "reason": {"kind": "completed"}}},
    ])

    # Session exists first
    items = client.get("/v1/sessions?namespace=travel", headers=auth_headers()).json()
    assert any(i["session_id"] == session_id for i in items)

    # Delete it
    response = client.delete(f"/v1/sessions/travel/{session_id}", headers=auth_headers())
    assert response.status_code == 200
    assert response.json() == {"deleted": True}

    # Gone from the list and the store
    items = client.get("/v1/sessions?namespace=travel", headers=auth_headers()).json()
    assert not any(i["session_id"] == session_id for i in items)
    detail = client.get(f"/v1/sessions/travel/{session_id}/history", headers=auth_headers())
    assert detail.status_code == 404


def test_delete_session_endpoint_missing_is_404(client):
    import uuid as _uuid
    response = client.delete(f"/v1/sessions/travel/{_uuid.uuid4()}", headers=auth_headers())
    assert response.status_code == 404


def test_history_shows_corrected_answer_not_the_rejected_one(settings):
    session_id = str(uuid.uuid4())

    def envelope(msg):
        return json.dumps({
            "assistant_message": msg,
            "phase": "delivered",
            "roadbook_markdown": None,
            "warnings": [],
        }, ensure_ascii=False)

    correction = "The previous final response was not valid for this API. phase must be ..."
    events = [
        {"type": "session", "id": session_id, "createdAt": 1792145000000},
        {"type": "turn/start", "time": 1792145000000, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145000001, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "帮我规划成都"}]}},
        {"type": "assistant/message", "time": 1792145000002, "data": {"message": {"content": [{"type": "text", "text": envelope("未通过校验的第一次回答")}]}}},
        {"type": "turn/start", "time": 1792145000010, "data": {"turn": 2}},
        {"type": "user/message", "time": 1792145000011, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": correction}]}},
        {"type": "assistant/message", "time": 1792145000012, "data": {"message": {"content": [{"type": "text", "text": envelope("用户实际看到的回答")}]}}},
    ]
    write_session(settings.dsh_home, session_id, events)

    history = get_history(settings, "travel", session_id)
    assert len(history["turns"]) == 1
    assert history["turns"][0]["user_message"] == "帮我规划成都"
    assert history["turns"][0]["message"] == "用户实际看到的回答"


def test_history_normalizes_string_warnings_and_code_fence(settings):
    session_id = str(uuid.uuid4())
    fenced = "```json\n" + json.dumps({
        "assistant_message": "行程如下",
        "phase": "delivered",
        "roadbook_markdown": "## 行程 Overview\n\n| Day 1 | 京都 | 伏见稻荷 |",
        "warnings": "单条字符串告警",
    }, ensure_ascii=False) + "\n```"
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145000000},
        {"type": "turn/start", "time": 1792145000000, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145000001, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "京都两日"}]}},
        {"type": "assistant/message", "time": 1792145000002, "data": {"message": {"content": [{"type": "text", "text": fenced}]}}},
    ])
    turn = get_history(settings, "travel", session_id)["turns"][0]
    assert isinstance(turn["warnings"], list)
    assert turn["warnings"] == ["单条字符串告警"]
    assert turn["roadbook"]["overview"][0]["region"] == "京都"


def test_session_owner_isolation(settings):
    import pytest
    from app.services.session_store import claim_session_owner

    alice_id, bob_id = str(uuid.uuid4()), str(uuid.uuid4())
    for sid in (alice_id, bob_id):
        write_session(settings.dsh_home, sid, [
            {"type": "session", "id": sid, "createdAt": 1792145015425},
            {"type": "turn/start", "time": 1792145015430, "data": {"turn": 1}},
            {"type": "user/message", "time": 1792145015431, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "帮我规划"}]}},
        ])
    claim_session_owner(settings, "travel", alice_id, "alice")
    claim_session_owner(settings, "travel", bob_id, "bob")

    alice_list = list_sessions(settings, "travel", owner="alice")
    assert [item["session_id"] for item in alice_list] == [alice_id]

    assert get_history(settings, "travel", alice_id, owner="alice") is not None
    with pytest.raises(FileNotFoundError):
        get_history(settings, "travel", alice_id, owner="bob")
    assert delete_session(settings, "travel", alice_id, owner="bob") is False
    assert delete_session(settings, "travel", bob_id, owner="bob") is True

    with pytest.raises(PermissionError):
        claim_session_owner(settings, "travel", alice_id, "bob")


def test_session_owner_required_without_header(settings):
    import pytest

    strict = settings.model_copy(update={"session_owner_required": True})
    with pytest.raises(PermissionError):
        list_sessions(strict, "travel")


def test_history_shows_corrected_answer_not_the_rejected_one(settings):
    session_id = str(uuid.uuid4())

    def envelope(msg):
        return json.dumps({
            "assistant_message": msg,
            "phase": "delivered",
            "roadbook_markdown": None,
            "warnings": [],
        }, ensure_ascii=False)

    correction = "The previous final response was not valid for this API. phase must be ..."
    events = [
        {"type": "session", "id": session_id, "createdAt": 1792145000000},
        {"type": "turn/start", "time": 1792145000000, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145000001, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "帮我规划成都"}]}},
        {"type": "assistant/message", "time": 1792145000002, "data": {"message": {"content": [{"type": "text", "text": envelope("未通过校验的第一次回答")}]}}},
        {"type": "turn/start", "time": 1792145000010, "data": {"turn": 2}},
        {"type": "user/message", "time": 1792145000011, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": correction}]}},
        {"type": "assistant/message", "time": 1792145000012, "data": {"message": {"content": [{"type": "text", "text": envelope("用户实际看到的回答")}]}}},
    ]
    write_session(settings.dsh_home, session_id, events)

    history = get_history(settings, "travel", session_id)
    assert len(history["turns"]) == 1
    assert history["turns"][0]["user_message"] == "帮我规划成都"
    assert history["turns"][0]["message"] == "用户实际看到的回答"


def test_history_normalizes_string_warnings_and_code_fence(settings):
    session_id = str(uuid.uuid4())
    fenced = "```json\n" + json.dumps({
        "assistant_message": "行程如下",
        "phase": "delivered",
        "roadbook_markdown": "## 行程 Overview\n\n| Day 1 | 京都 | 伏见稻荷 |",
        "warnings": "单条字符串告警",
    }, ensure_ascii=False) + "\n```"
    write_session(settings.dsh_home, session_id, [
        {"type": "session", "id": session_id, "createdAt": 1792145000000},
        {"type": "turn/start", "time": 1792145000000, "data": {"turn": 1}},
        {"type": "user/message", "time": 1792145000001, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "京都两日"}]}},
        {"type": "assistant/message", "time": 1792145000002, "data": {"message": {"content": [{"type": "text", "text": fenced}]}}},
    ])
    turn = get_history(settings, "travel", session_id)["turns"][0]
    assert isinstance(turn["warnings"], list)
    assert turn["warnings"] == ["单条字符串告警"]
    assert turn["roadbook"]["overview"][0]["region"] == "京都"


def test_session_owner_isolation(settings):
    import pytest
    from app.services.session_store import claim_session_owner

    alice_id, bob_id = str(uuid.uuid4()), str(uuid.uuid4())
    for sid in (alice_id, bob_id):
        write_session(settings.dsh_home, sid, [
            {"type": "session", "id": sid, "createdAt": 1792145015425},
            {"type": "turn/start", "time": 1792145015430, "data": {"turn": 1}},
            {"type": "user/message", "time": 1792145015431, "data": {"source": {"kind": "user"}, "content": [{"type": "text", "text": "帮我规划"}]}},
        ])
    claim_session_owner(settings, "travel", alice_id, "alice")
    claim_session_owner(settings, "travel", bob_id, "bob")

    alice_list = list_sessions(settings, "travel", owner="alice")
    assert [item["session_id"] for item in alice_list] == [alice_id]

    assert get_history(settings, "travel", alice_id, owner="alice") is not None
    with pytest.raises(FileNotFoundError):
        get_history(settings, "travel", alice_id, owner="bob")
    assert delete_session(settings, "travel", alice_id, owner="bob") is False
    assert delete_session(settings, "travel", bob_id, owner="bob") is True

    with pytest.raises(PermissionError):
        claim_session_owner(settings, "travel", alice_id, "bob")


def test_session_owner_required_without_header(settings):
    import pytest

    strict = settings.model_copy(update={"session_owner_required": True})
    with pytest.raises(PermissionError):
        list_sessions(strict, "travel")
