"""Request models for the ingest API.

PII guard: `SessionIn` ignores unknown fields, so a raw `user_id` sent by mistake is dropped at parse time
and can never reach the database. `user_ref` must already be a masked pseudonym.
"""
from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

USER_REF_RE = re.compile(r"^u_([0-9a-f]{12}|anonymous|unknown)$")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}$")
STORY_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Breakdown(_Base):
    name: str = Field(min_length=1, max_length=120)
    runs: int = Field(ge=0)
    duration_ms: int = Field(ge=0)


class ModelUsage(_Base):
    model: str = Field(min_length=1, max_length=120)
    calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class Otel(_Base):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_read_tokens: int = Field(ge=0)
    cache_write_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    ai_credits: float = Field(ge=0)
    llm_calls: int = Field(ge=0)
    llm_duration_ms: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    tool_errors: int = Field(ge=0)
    tool_duration_ms: int = Field(ge=0)


class SessionIn(_Base):
    session_id: str
    user_ref: str
    story_keys: list[str] = Field(min_length=1, max_length=20)
    story_title: str = Field(default="", max_length=500)
    final_stage: str = Field(min_length=1, max_length=40)
    started_at: datetime
    ended_at: datetime
    overall_ms: int = Field(ge=0)
    manual_review_ms: int = Field(ge=0)
    prompt_count: int = Field(ge=0)
    retry_count: int | None = Field(default=None, ge=0)
    error_count: int | None = Field(default=None, ge=0)
    subagents: list[Breakdown] = Field(default_factory=list, max_length=50)
    skills: list[Breakdown] = Field(default_factory=list, max_length=50)
    otel: Otel | None = None
    models: list[ModelUsage] = Field(default_factory=list, max_length=50)

    @field_validator("session_id")
    @classmethod
    def _session_id(cls, value: str) -> str:
        if not SESSION_ID_RE.match(value):
            raise ValueError("invalid session id")
        return value

    @field_validator("user_ref")
    @classmethod
    def _user_ref_is_masked(cls, value: str) -> str:
        if not USER_REF_RE.match(value):
            raise ValueError("user_ref must be a masked pseudonym (u_<12 hex>, u_anonymous or u_unknown)")
        return value

    @field_validator("story_keys")
    @classmethod
    def _story_keys(cls, value: list[str]) -> list[str]:
        if not all(STORY_KEY_RE.match(key) for key in value):
            raise ValueError("invalid story key")
        return sorted({key.upper() for key in value})

    @field_validator("story_title")
    @classmethod
    def _scrub_title(cls, value: str) -> str:
        return " ".join(EMAIL_RE.sub("[redacted]", value).split())

    @model_validator(mode="after")
    def _end_after_start(self) -> "SessionIn":
        if self.ended_at < self.started_at:
            raise ValueError("ended_at is before started_at")
        return self
