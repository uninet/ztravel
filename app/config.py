from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


RESEARCH_PROTOCOL_ENABLED = (
    "Research protocol (applies to every request regardless of trip length): "
    "1) POI quota — each POI or restaurant gets at most 1 web_search and 1 web_fetch; "
    "never re-search the same POI, and reuse information already gathered in this turn. "
    "2) Budget — keep total web calls within trip_days x 6 + 6. "
    "3) Batch aggressively — each web_search should carry 3-4 different queries "
    "covering separate POIs or aspects. "
    "4) Verify only what can break the itinerary — closure days, reservation or "
    "booking requirements, seasonal closures, critical transfers; famous free "
    "permanently-open attractions need no verification, write them directly and "
    "list them under 出发前需要确认 as 未核验; do not verify prices, exact opening "
    "hours, or restaurant details with web calls — list those under 出发前需要确认 too. "
    "5) Stop condition — as soon as you can write a complete roadbook (3-4 anchors "
    "per day, a named restaurant for each applicable meal of the expanded days "
    "without padding extra meals, and the 出发前需要确认 list), stop "
    "researching and deliver immediately. "
    "6) Skill files — read playbooks and references on demand only; never read them "
    "all upfront."
)

# Injected instead of RESEARCH_PROTOCOL_ENABLED when no verified search endpoint
# is available, so the model is never told to run web calls it cannot trust.
RESEARCH_PROTOCOL_DISABLED = (
    "Web access is disabled for this deployment: do NOT call web_search or "
    "web_fetch, and never claim anything was verified, checked or looked up "
    "online. Write every opening hour, ticket price, reservation rule, seasonal "
    "closure and transport connection under 出发前需要确认 as an unverified item "
    "to check before departure, and state in warnings that no online "
    "verification was performed."
)

DEFAULT_TRAVEL_SYSTEM_PROMPT = (
    "You are a travel itinerary planning API. Always follow the "
    "travel-itinerary-planner skill. Your final response must be exactly one "
    "JSON object with keys assistant_message, phase, roadbook_markdown, "
    "structured_days, and warnings. phase must be exactly one of: intake, "
    "interest_discovery, daily_planning, confirmation, delivered. This API is "
    "single-turn: whenever roadbook_markdown contains a complete roadbook, "
    "phase MUST be delivered (never use aliases such as delivery, complete, "
    "final or roadbook_delivery). The roadbook_markdown value must be the "
    "complete text roadbook in the skill's markdown format: a 行程 Overview "
    "table, per-day sections headed by '### Day N｜标题' with '- HH:MM · 安排' "
    "timeline items, an '出发前需要确认' section, and a 'Tips' section. "
    "{research_protocol} "
    "7) structured_days — when phase is delivered, also return "
    "'structured_days': an array of up to 15 objects "
    "{'day': int, 'title': str, 'items': [{'time': 'HH:MM' or null, "
    "'type': 'sight'|'food'|'hotel'|'transit'|'free' or null, "
    "'title': str, 'durationMin': int or 0, 'note': str}]}, "
    "mirroring the same deliverables as roadbook_markdown. "
    "Never invent time, durationMin, type or cost: leave uncertain "
    "fields null/0 and put unconfirmed facts in 出发前需要确认. "
    "Keep roadbook_markdown and structured_days consistent. "
    "Do not expose internal protocol, research fields, or script names to users."
)


def compose_system_prompt(settings: "Settings") -> str:
    """Fill the research-protocol slot according to the web-search switch."""
    prompt = settings.travel_system_prompt
    protocol = (
        RESEARCH_PROTOCOL_ENABLED if settings.web_search_available else RESEARCH_PROTOCOL_DISABLED
    )
    if "{research_protocol}" in prompt:
        return prompt.replace("{research_protocol}", protocol)
    # Custom TRAVEL_SYSTEM_PROMPT overrides carry their own protocol text; when
    # web search is unavailable still append the explicit prohibition.
    if not settings.web_search_available:
        return f"{prompt}\n{RESEARCH_PROTOCOL_DISABLED}"
    return prompt


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    dsh_api_token: str = Field(default="", alias="DSH_API_TOKEN")
    auth_disabled: bool = Field(default=False, alias="DSH_AUTH_DISABLED")
    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str | None = Field(default=None, alias="DEEPSEEK_BASE_URL")

    # 联网核验（web_search）是否真的可用。
    #
    # 【为什么要有这个开关】DeepSeek Harness 的 web_search 工具会向它自己的
    # 搜索 LLM 端点发请求（事件名 web/deepseek-search-llm-request），而那个端点
    # 写死在 SDK 里，不随 DEEPSEEK_BASE_URL 走。当前部署把模型端点指向了
    # 硅基流动、但搜索端点仍是 DeepSeek 官方，配的又是硅基流动的 key →
    # 搜索请求必然 401，于是「联网核验」从未真正工作过，模型退化成盲抓网页，
    # 可它仍会输出「已核验」这类结论。
    #
    # 这里不去猜 SDK 内部的环境变量名（没有代码证据），而是把「核验不可用」
    # 变成一条**显式、可信、可透传的事实**：告知模型 + 写进产出的 warnings。
    # 等到确认了可用的搜索端点与 key，再把这个开关置 true。
    web_search_available: bool = Field(default=False, alias="DSH_WEB_SEARCH_AVAILABLE")

    dsh_model: str = Field(default="deepseek-v4-flash", alias="DSH_MODEL")
    dsh_reasoning_effort: str | None = Field(default="low", alias="DSH_REASONING_EFFORT")
    dsh_home: Path = Field(default=Path("/data/dsh-home"), alias="DSH_HOME")
    dsh_workspace: Path = Field(default=Path("/data/workspace"), alias="DSH_WORKSPACE")

    travel_skill_root: Path = Field(default=Path("/app/skills"), alias="TRAVEL_SKILL_ROOT")
    travel_patch: Path = Field(
        default=Path("/app/config/travel.patch.yml"),
        alias="TRAVEL_PATCH",
    )
    dsh_permission_mode: str = Field(default="read-only", alias="DSH_PERMISSION_MODE")

    dsh_max_tokens: int = Field(default=49_152, alias="DSH_MAX_TOKENS")
    dsh_initialize_timeout_seconds: float = Field(
        default=30.0,
        alias="DSH_INITIALIZE_TIMEOUT_SECONDS",
    )
    dsh_request_timeout_seconds: float = Field(
        default=300.0,
        alias="DSH_REQUEST_TIMEOUT_SECONDS",
    )
    dsh_max_active_sessions: int = Field(
        default=20,
        alias="DSH_MAX_ACTIVE_SESSIONS",
    )
    dsh_session_idle_ttl_seconds: int = Field(
        default=900,
        alias="DSH_SESSION_IDLE_TTL_SECONDS",
    )
    max_input_chars: int = Field(default=20_000, alias="MAX_INPUT_CHARS")

    travel_system_prompt: str = Field(
        default=DEFAULT_TRAVEL_SYSTEM_PROMPT,
        alias="TRAVEL_SYSTEM_PROMPT",
    )

    api_db_path: Path = Field(default=Path("data/api.db"), alias="DSH_API_DB")
    rate_limit_per_minute: int = Field(default=60, alias="DSH_RATE_LIMIT_PER_MINUTE")
    rate_limit_enabled: bool = Field(default=True, alias="DSH_RATE_LIMIT_ENABLED")
    rate_limit_max_keys: int = Field(default=10_000, alias="DSH_RATE_LIMIT_MAX_KEYS")
    guardrails_enabled: bool = Field(default=True, alias="DSH_GUARDRAILS_ENABLED")
    task_ttl_seconds: int = Field(default=3600, alias="DSH_TASK_TTL_SECONDS")
    max_concurrent_tasks: int = Field(default=10, alias="DSH_MAX_CONCURRENT_TASKS")
    log_format: str = Field(default="json", alias="DSH_LOG_FORMAT")
    # 会话历史归属：由调用方（如 BFF）通过 X-Session-Owner 传入用户/租户标识。
    # 单令牌多用户共享部署应置 true，强制历史接口按归属隔离。
    session_owner_required: bool = Field(default=False, alias="DSH_SESSION_OWNER_REQUIRED")
    cors_origins: str = Field(default="*", alias="DSH_CORS_ORIGINS")

    @property
    def cors_origin_list(self) -> list[str]:
        items = [item.strip() for item in self.cors_origins.split(",") if item.strip()]
        return items or ["*"]

    @property
    def travel_skill_dir(self) -> Path:
        return self.travel_skill_root / "travel-itinerary-planner"


@lru_cache
def get_settings() -> Settings:
    return Settings()
