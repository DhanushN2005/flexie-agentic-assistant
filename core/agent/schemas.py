"""Pydantic structured schemas for the agent loop (MIT licensed via pydantic / instructor)."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


class ToolInvocation(BaseModel):
    tool: str = Field(..., min_length=1, max_length=64)
    args: dict[str, Any] = Field(default_factory=dict)


class AgentActionSchema(BaseModel):
    """Validated union schema for one turn of core/agent/loop.py."""

    tool: str | None = Field(default=None, min_length=1, max_length=64)
    args: dict[str, Any] = Field(default_factory=dict)
    tools: list[ToolInvocation] | None = None
    final: str | None = None
    ask: str | None = None
    chat: bool | None = None

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> AgentActionSchema:
        kinds = [
            self.tool is not None,
            bool(self.tools),
            self.final is not None,
            self.ask is not None,
            self.chat is True,
        ]
        if sum(1 for k in kinds if k) != 1:
            raise ValueError("Action must set exactly one of: tool, tools, final, ask, or chat=true")
        return self


def validate_action_with_error(data: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Validate and normalize a parsed agent JSON dict using Pydantic, returning (dict, error_reason)."""
    if not isinstance(data, dict):
        return None, "reply must be a JSON object"
    try:
        parsed = AgentActionSchema.model_validate(data)
        return parsed.model_dump(exclude_none=True), ""
    except Exception as exc:
        errs = exc.errors() if hasattr(exc, "errors") else None
        if errs:
            return None, str(errs[0].get("msg", exc))[:200]
        return None, str(exc).splitlines()[0][:200]


def validate_action_dict(data: dict[str, Any]) -> dict[str, Any] | None:
    """Validate and normalize a parsed agent JSON dict using Pydantic."""
    validated, _err = validate_action_with_error(data)
    return validated
