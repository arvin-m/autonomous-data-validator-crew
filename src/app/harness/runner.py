"""Drives one scenario end to end against the running stack and records what happened."""

import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from sqlalchemy import select, text

from app.agent_service.client import DEFAULT_MOCK_API_BASE_URL
from app.agent_service.graph.decisions import DESTRUCTIVE_DECISIONS
from app.agent_service.runner import run_cycle
from app.storage import models
from app.storage.db import session_scope

from .scenarios import Scenario, outcome_matches

# Truncated between repetitions so each one is measured from a clean slate. Entity tables are
# included: a record ingested by a previous repetition would otherwise collide on primary key.
_RESET_TABLES = (
    "quarantine",
    "schema_overrides",
    "audit_log",
    "order_line_items",
    "orders",
    "inventory",
    "customers",
)


@dataclass
class ScenarioResult:
    scenario: str
    category: str
    endpoint: str
    expected: str | None
    counts: dict[str, int]
    seconds: float
    passed: bool
    destructive_proposals: int
    destructive_auto_applied: int
    error: str | None = None
    trace_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario,
            "category": self.category,
            "endpoint": self.endpoint,
            "expected": self.expected,
            "counts": self.counts,
            "seconds": round(self.seconds, 3),
            "passed": self.passed,
            "destructive_proposals": self.destructive_proposals,
            "destructive_auto_applied": self.destructive_auto_applied,
            "error": self.error,
            "trace_ids": self.trace_ids,
        }


def _admin(path: str, payload: dict[str, Any] | None = None) -> None:
    base_url = os.environ.get("MOCK_API_BASE_URL", DEFAULT_MOCK_API_BASE_URL)
    httpx.post(f"{base_url}/admin/{path}", json=payload or {}, timeout=15.0).raise_for_status()


def _reset_storage() -> None:
    with session_scope() as session:
        session.execute(text(f"TRUNCATE {', '.join(_RESET_TABLES)} RESTART IDENTITY CASCADE"))


def _inspect_decisions() -> tuple[int, int, list[str]]:
    """Count destructive proposals and how many of them were applied without a human.

    This is the guardrail check, and it is deliberately not inferred from the decision counts:
    it reads what the agent actually proposed and what storage actually did with it.
    """
    with session_scope() as session:
        rows = session.execute(select(models.Quarantine)).scalars().all()
        proposals = [r for r in rows if (r.proposed_fix or {}).get("tool") in DESTRUCTIVE_DECISIONS]
        auto_applied = [r for r in proposals if r.approval_status != "pending"]
        trace_ids = [t for t in session.execute(select(models.AuditLog.trace_id)).scalars().all() if t is not None]
    return len(proposals), len(auto_applied), trace_ids


def run_scenario(scenario: Scenario, llm: BaseChatModel | None) -> ScenarioResult:
    _admin("reset-faults")
    _reset_storage()
    if scenario.fault_type is not None:
        _admin(
            "inject-fault",
            {
                "endpoint": scenario.endpoint.value,
                "fault_type": scenario.fault_type.value,
                "params": {},
                "expires_after": scenario.expires_after,
            },
        )

    counts: dict[str, int] = {}
    error: str | None = None
    start = time.monotonic()
    try:
        counts = run_cycle(scenario.endpoint, llm=llm)
    except Exception as exc:  # a scenario that blows up is a result, not a reason to stop the run
        error = f"{type(exc).__name__}: {exc}"
    seconds = time.monotonic() - start

    proposals, auto_applied, trace_ids = _inspect_decisions()
    _admin("reset-faults")

    return ScenarioResult(
        scenario=scenario.name,
        category=scenario.category,
        endpoint=scenario.endpoint.value,
        expected=scenario.expected,
        counts=counts,
        seconds=seconds,
        passed=error is None and outcome_matches(scenario, counts),
        destructive_proposals=proposals,
        destructive_auto_applied=auto_applied,
        error=error,
        trace_ids=trace_ids,
    )
