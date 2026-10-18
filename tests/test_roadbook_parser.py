from __future__ import annotations

from app.services.roadbook_parser import parse_roadbook


SAMPLE = """## 行程 Overview

| 日期 | 城市 / 区域 | 今日安排 |
|---|---|---|
| Day 1 | 京都 | 伏见稻荷、河原町散步、鸭川黄昏 |
| Day 2 | 京都 | 清水寺、二年坂 |

## 最终行程

### Day 1｜京都吃逛

- 09:00 · 伏见稻荷大社
- 12:30 · 午餐｜具名餐厅
- 14:00 · 锦市场与河原町

### Day 2：清水寺与二年坂

- 09:30 · 清水寺
- 自由散步二年坂

## 出发前需要确认

- 清水寺开放时间
- 是否需要预约

## Tips

- 清晨人流较少
- 穿好走的鞋
"""


def test_parse_full_sample():
    result = parse_roadbook(SAMPLE)
    assert result is not None
    assert result["intro"] is None
    assert result["overview"] == [
        {"day": "Day 1", "region": "京都", "summary": "伏见稻荷、河原町散步、鸭川黄昏"},
        {"day": "Day 2", "region": "京都", "summary": "清水寺、二年坂"},
    ]
    assert len(result["days"]) == 2
    assert result["days"][0]["day"] == "Day 1"
    assert result["days"][0]["title"] == "京都吃逛"
    assert result["days"][0]["items"] == [
        {"time": "09:00", "text": "伏见稻荷大社"},
        {"time": "12:30", "text": "午餐｜具名餐厅"},
        {"time": "14:00", "text": "锦市场与河原町"},
    ]
    # '：' separator and items without a time are tolerated
    assert result["days"][1]["title"] == "清水寺与二年坂"
    assert result["days"][1]["items"] == [
        {"time": "09:30", "text": "清水寺"},
        {"time": None, "text": "自由散步二年坂"},
    ]
    assert result["confirmations"] == ["清水寺开放时间", "是否需要预约"]
    assert result["tips"] == ["清晨人流较少", "穿好走的鞋"]


def test_parse_returns_none_for_empty_or_unstructured():
    assert parse_roadbook(None) is None
    assert parse_roadbook("") is None
    assert parse_roadbook("   \n  ") is None
    assert parse_roadbook("随便一段话，没有任何路书结构") is None


def test_parse_tolerates_missing_sections():
    result = parse_roadbook("## 行程 Overview\n\n| Day 1 | 成都 | 熊猫基地 |")
    assert result is not None
    assert result["overview"] == [{"day": "Day 1", "region": "成都", "summary": "熊猫基地"}]
    assert result["days"] == []
    assert result["confirmations"] == []
    assert result["tips"] == []


def test_parse_captures_intro_before_first_heading():
    markdown = "这两天以逛吃为主，不跨城。\n\n## 行程 Overview\n\n| Day 1 | 成都 | 宽窄巷子 |"
    result = parse_roadbook(markdown)
    assert result is not None
    assert result["intro"] == "这两天以逛吃为主，不跨城。"


def test_parse_day_without_title():
    result = parse_roadbook("### Day 3\n\n- 10:00 · 独立宫")
    assert result is not None
    assert result["days"] == [{"day": "Day 3", "title": None, "items": [{"time": "10:00", "text": "独立宫"}]}]
