from typing import Any, TypedDict

from langchain_core.messages import BaseMessage


class AgentState(TypedDict, total=False):
    trace_id: str | None
    entity_type: str
    natural_key: str | None
    record: dict[str, Any] | None
    failure_category: str
    check: str
    field: str | None
    message: str
    prior_attempts: int
    needs_attention: bool
    messages: list[BaseMessage]
    repair_tool: str | None
    repair_args: dict[str, Any]
    confidence: float
    destructive: bool
    route: str | None
    decision: str | None
    quarantine_id: int | None
    reasoning_trace: list[str]
