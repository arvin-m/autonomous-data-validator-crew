import json
import os
from typing import Any

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel

from app.mock_api.faults import EndpointName
from app.storage.db import session_scope
from app.validation.results import (
    BatchFinding,
    BatchValidationResult,
    RecordValidationResult,
    ResponseValidationResult,
)
from app.validation.service import validate, validate_response_health

from .client import UPSTREAM_TIMEOUT_THRESHOLD_SECONDS, fetch_records
from .graph.builder import build_graph
from .graph.state import AgentState
from .tracing import invoke_config, new_trace_id

# Shared with the retry executor so detection and verification agree - see client.py.
UPSTREAM_INSTABILITY_TIMEOUT_THRESHOLD = UPSTREAM_TIMEOUT_THRESHOLD_SECONDS

# Exported so callers that need to *report* which model ran cannot drift from the one that
# actually ran. The harness records this in its results file.
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-5"


def configured_model_name() -> str:
    return os.environ.get("ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL)


def _record_incident(entity_type: EndpointName, result: RecordValidationResult, record: dict[str, Any]) -> AgentState:
    first = result.failures[0]
    message = "; ".join(f.message for f in result.failures)
    return AgentState(
        entity_type=entity_type.value,
        natural_key=result.natural_key,
        record=record,
        records=[record],
        affected_count=1,
        failure_category=first.category.value,
        check="structural",
        field=first.field,
        message=message,
        prior_attempts=0,
        messages=[],
        reasoning_trace=[],
    )


def _signature(incident: AgentState) -> tuple[str, str, str | None, str]:
    """What makes two record failures 'the same incident'. A schema change upstream hits every
    record in the batch identically; asking the model about each one separately costs an LLM
    call per record and buries the human in identical approvals for a single root cause."""
    return (
        incident["failure_category"],
        incident["check"],
        incident.get("field"),
        incident["message"],
    )


def _group_record_incidents(incidents: list[AgentState]) -> list[AgentState]:
    grouped: dict[tuple[str, str, str | None, str], AgentState] = {}
    for incident in incidents:
        key = _signature(incident)
        existing = grouped.get(key)
        if existing is None:
            grouped[key] = incident
            continue
        # The first record stays the representative the model reasons about; the rest ride
        # along so a repair or approval can be applied to the whole group.
        existing["records"].append(incident["record"])
        existing["affected_count"] += 1
    return list(grouped.values())


def _finding_incident(entity_type: EndpointName, finding: BatchFinding) -> AgentState:
    return AgentState(
        entity_type=entity_type.value,
        natural_key=None,
        record=None,
        records=[],
        affected_count=0,
        failure_category=finding.category.value,
        check=finding.check,
        field=finding.field,
        message=finding.message,
        prior_attempts=0,
        messages=[],
        reasoning_trace=[],
    )


def _response_incident(entity_type: EndpointName, health: ResponseValidationResult) -> AgentState:
    return AgentState(
        entity_type=entity_type.value,
        natural_key=None,
        record=None,
        records=[],
        affected_count=0,
        failure_category=health.category.value,
        check=health.check,
        field=None,
        message=health.message,
        prior_attempts=0,
        messages=[],
        reasoning_trace=[],
    )


def build_incidents(
    entity_type: EndpointName, records: list[dict[str, Any]], result: BatchValidationResult
) -> list[AgentState]:
    record_incidents = [
        _record_incident(entity_type, record_result, record)
        for record_result, record in zip(result.record_results, records)
        if not record_result.passed
    ]
    incidents = _group_record_incidents(record_incidents)
    # Batch findings and response-level checks are already one per batch - nothing to group.
    incidents.extend(_finding_incident(entity_type, finding) for finding in result.batch_findings)
    return incidents


def _default_llm() -> BaseChatModel:
    return ChatAnthropic(model=configured_model_name())


def run_cycle(entity_type: EndpointName, llm: BaseChatModel | None = None) -> dict[str, int]:
    """Fetch entity_type from the mock upstream API, validate it, and run the agent graph
    over every incident found. One session_scope() commit per incident, so one bad
    incident does not roll back others already persisted in the same cycle."""
    llm = llm or _default_llm()
    status_code, elapsed_seconds, raw_body = fetch_records(entity_type)

    health = validate_response_health(
        status_code, elapsed_seconds, raw_body, timeout_threshold=UPSTREAM_INSTABILITY_TIMEOUT_THRESHOLD
    )
    if health is not None:
        incidents = [_response_incident(entity_type, health)]
    else:
        records = json.loads(raw_body)
        result = validate(entity_type, records)
        incidents = build_incidents(entity_type, records, result)

    counts = {"repaired": 0, "quarantined": 0, "escalated": 0}
    for incident in incidents:
        trace_id = new_trace_id()
        incident["trace_id"] = trace_id
        config = invoke_config(trace_id, incident["entity_type"], incident["failure_category"])
        with session_scope() as session:
            graph = build_graph(llm, session, fetch_records)
            final_state = graph.invoke(incident, config=config)
        decision = final_state.get("decision", "escalated")
        counts[decision] = counts.get(decision, 0) + 1
    return counts
