from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TravelPhase = Literal[
    "intake",
    "interest_discovery",
    "daily_planning",
    "confirmation",
    "delivered",
]

RoadbookFormat = Literal["json", "markdown", "both"]


class TravelTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = None
    message: str = Field(min_length=1)
    roadbook_format: RoadbookFormat = Field(
        default="both",
        description=(
            "Which roadbook representations to return: 'json' returns the structured "
            "roadbook, 'markdown' returns roadbook_markdown, 'both' returns both."
        ),
    )

    @field_validator("message")
    @classmethod
    def _reject_blank_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message must not be blank")
        return value


class TravelTurnResponse(BaseModel):
    session_id: str
    message: str = Field(min_length=1)
    phase: TravelPhase
    roadbook_format: RoadbookFormat
    roadbook: dict[str, Any] | None = None
    roadbook_markdown: str | None = None
    structured_days: list[dict[str, Any]] | None = None
    warnings: list[str]
