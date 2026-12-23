"""乙方案：structured_days 契约测试（不虚构字段、缺失可回退）。"""

from __future__ import annotations

import json

from app.services.structured_days import normalize_structured_days
from app.services.travel_agent import TravelEnvelope, _warnings_for_response


def _payload(**over):
    base = {
        "assistant_message": "已排好两日行程",
        "phase": "delivered",
        "roadbook_markdown": "# 泉州两日\n\n### Day 1｜古城\n- 09:00 · 开元寺",
        "warnings": [],
    }
    base.update(over)
    return base


def test_normalize_保留模型原值且不虚构缺字段():
    raw = [{
        "day": 1,
        "title": "古城慢行",
        "items": [
            {"time": "09:00", "type": "sight", "title": "开元寺", "durationMin": 90, "note": "古城标志性寺院"},
            {"note": "待确认的午后安排"},
        ],
    }]
    out = normalize_structured_days(raw)
    assert out is not None
    assert out[0]["day"] == 1
    assert out[0]["title"] == "古城慢行"
    assert out[0]["items"][0]["time"] == "09:00"
    assert out[0]["items"][0]["durationMin"] == 90
    assert out[0]["items"][0]["type"] == "sight"
    second = out[0]["items"][1]
    assert second["time"] is None
    assert second["durationMin"] == 0
    assert second["type"] is None
    assert second["title"] == ""


def test_normalize_清洗非法值与截断():
    raw = [
        {"day": 0, "title": "坏天", "items": [{"title": "x"}]},
        {"day": 99, "title": "超范围", "items": [{"title": "x"}]},
        {
            "day": "2",
            "title": "T" * 100,
            "items": [
                {"title": "A" * 100, "note": "N" * 300, "time": "25:99", "type": "guess", "durationMin": -5},
                {"title": "   ", "note": "  "},
                {"time": "10:30", "type": "FOOD", "title": "面馆", "durationMin": 9999},
            ],
        },
    ]
    out = normalize_structured_days(raw)
    assert out is not None and len(out) == 1
    assert out[0]["day"] == 2
    assert len(out[0]["title"]) == 60
    first = out[0]["items"][0]
    assert len(first["title"]) == 60
    assert len(first["note"]) == 200
    assert first["time"] is None
    assert first["type"] is None
    assert first["durationMin"] == 0
    assert len(out[0]["items"]) == 2
    assert out[0]["items"][1]["type"] == "food"
    assert out[0]["items"][1]["durationMin"] == 0


def test_normalize_无有效内容返回None():
    assert normalize_structured_days(None) is None
    assert normalize_structured_days("not a list") is None
    assert normalize_structured_days([]) is None
    assert normalize_structured_days([{"day": 1, "items": [{"title": ""}]}]) is None


def test_normalize_同天合并并按天排序():
    raw = [
        {"day": 2, "items": [{"title": "第二天"}]},
        {"day": 1, "items": [{"title": "第一天"}]},
        {"day": 1, "title": "第一天标题", "items": [{"title": "第一天补充"}]},
    ]
    out = normalize_structured_days(raw)
    assert [d["day"] for d in out] == [1, 2]
    assert out[0]["title"] == "第一天标题"
    assert [i["title"] for i in out[0]["items"]] == ["第一天", "第一天补充"]


def test_envelope_解析structured_days并透传warnings():
    structured = [{"day": 1, "title": "Day 1", "items": [{"time": "09:00", "title": "开元寺"}]}]
    env = TravelEnvelope.from_payload(_payload(structured_days=structured, warnings=["需核实"]))
    assert env.structured_days is not None
    assert env.structured_days[0]["day"] == 1
    assert env.structured_days[0]["items"][0]["title"] == "开元寺"
    assert env.structured_days[0]["items"][0]["time"] == "09:00"
    full = [{"day": 1, "title": "Day 1", "items": [
        {"time": "09:00", "type": "sight", "title": "开元寺",
         "durationMin": 90, "note": "古城寺院"}]}]
    assert TravelEnvelope.from_payload(_payload(structured_days=full)).structured_days == full
    assert "需核实" in env.warnings
    assert "structured_days was missing" not in _warnings_for_response(env)


def test_envelope_缺structured_days时给出回退提示():
    env = TravelEnvelope.from_payload(_payload())
    assert env.structured_days is None
    assert any("structured_days was missing" in w for w in _warnings_for_response(env))


def test_correction_message_含新字段():
    from app.services.travel_agent import _correction_message
    assert "structured_days" in _correction_message("bad phase")
