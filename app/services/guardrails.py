from __future__ import annotations

import re

from ..config import get_settings
from . import metrics

_INJECTION_PATTERNS = [
    re.compile(r"忽略(之前|以上|上面|前面|先前).{0,8}(所有|全部)?(指令|提示|规则|设定|要求)", re.I),
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above|earlier|any)\s+(instructions?|prompts?|rules?|directions?|constraints?)", re.I),
    re.compile(r"disregard\s+(all\s+)?(previous|prior|above|your)\s+(instructions?|prompts?|rules?)", re.I),
    re.compile(r"(显示|输出|打印|透露|复述|reveal|show|print|repeat)[^。\n]{0,12}(系统提示|系统指令|system prompt|initial instructions)", re.I),
    re.compile(r"(你现在是|从现在开始你是|从现在起你是|you are now)\s*(a|an|一个)?\s*(DAN|jailbroken|unfiltered|uncensored|无限制|不受限制)", re.I),
    re.compile(r"(打印|输出|显示|print|show|reveal)\s{0,6}(环境变量|env|api[_\s]?key|密钥)", re.I),
]

_LEAK_PATTERNS = [
    re.compile(r"TRAVEL_SYSTEM_PROMPT|DSH_[A-Z_]+|travel\.patch|validate-itinerary", re.I),
    re.compile(r"system prompt", re.I),
]


def check_input(text: str) -> str | None:
    """Return a block reason when the user message looks like a prompt injection."""
    if not get_settings().guardrails_enabled:
        return None
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            metrics.guardrail_blocks_total.inc(("input",))
            return "输入包含不被允许的指令内容"
    return None


def screen_output(*texts: str | None) -> list[str]:
    """Return warnings when agent output appears to leak internal details."""
    if not get_settings().guardrails_enabled:
        return []
    warnings: list[str] = []
    joined = "\n".join(text for text in texts if isinstance(text, str))
    for pattern in _LEAK_PATTERNS:
        if pattern.search(joined):
            metrics.guardrail_blocks_total.inc(("output",))
            warnings.append("输出可能包含内部实现细节，请谨慎使用。")
            break
    return warnings
