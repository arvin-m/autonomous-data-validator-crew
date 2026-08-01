import os
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.mock_api.faults import EndpointName
from app.storage import repository

from ..notifications import EscalationNotification, Notifier
from .decisions import (
    DECISION_SCHEMAS,
    DESTRUCTIVE_DECISIONS,
    THRESHOLD_EXEMPT_DECISIONS,
    CoerceOrBackfillField,
    QuarantineRecordDecision,
    RetryUpstreamCall,
)
from .state import AgentState
from .tools import FetchFn, coerce_or_backfill_field, quarantine_record_tool, retry_upstream_call

MAX_REPAIR_ATTEMPTS = 2
# Conservative by default: a wrongly auto-applied fix is costlier than a human spending a
# minute reviewing a queued item. Tunable per-deployment risk tolerance without a code change.
CONFIDENCE_THRESHOLD = float(os.environ.get("CONFIDENCE_THRESHOLD", "0.8"))

_NATURAL_KEY_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "customer_id",
    EndpointName.INVENTORY: "sku",
    EndpointName.ORDERS: "order_id",
}


def _clamp(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def monitor_node(state: AgentState) -> dict:
    trace = list(state.get("reasoning_trace", []))
    prior_attempts = state.get("prior_attempts", 0)
    trace.append(
        f"monitor: category={state['failure_category']} check={state['check']} prior_attempts={prior_attempts}"
    )
    if prior_attempts >= MAX_REPAIR_ATTEMPTS:
        trace.append(f"monitor: prior_attempts >= {MAX_REPAIR_ATTEMPTS}, escalating without another repair attempt")
        return {"needs_attention": False, "reasoning_trace": trace}
    trace.append("monitor: incident needs attention, routing to validate")
    return {"needs_attention": True, "reasoning_trace": trace}


def validate_node(state: AgentState) -> dict:
    trace = list(state["reasoning_trace"])
    record = state.get("record")
    entity_type = EndpointName(state["entity_type"])
    if record is not None:
        try:
            repository.validate_record(entity_type, record)
            trace.append(
                f"validate: record passes structural (pydantic) checks; "
                f"flagged by {state['check']} - {state['message']}"
            )
        except ValidationError as exc:
            errors = exc.errors()
            detail = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors)
            trace.append(f"validate: structural re-check failed -> {detail}")
    else:
        trace.append(f"validate: response-level check -> {state['check']}: {state['message']}")
    return {"reasoning_trace": trace}


def repair_node(state: AgentState, llm: BaseChatModel) -> dict:
    trace = list(state["reasoning_trace"])
    prompt = (
        "A record ingestion pipeline flagged a failure. Choose exactly one response: retry "
        "the upstream call, coerce/backfill the field, quarantine the record, or propose a "
        "schema change. Report your confidence (0-1) and a short rationale.\n"
        "affected_records is how many records in this batch failed identically; a high count "
        "means systemic upstream drift rather than one malformed row. One record below is "
        "shown as representative, and your decision is applied to all of them.\n"
        f"entity_type={state['entity_type']}\n"
        f"failure_category={state['failure_category']}\n"
        f"check={state['check']}\n"
        f"field={state.get('field')}\n"
        f"message={state['message']}\n"
        f"affected_records={state.get('affected_count', 1)}\n"
        f"record={state.get('record')}\n"
    )
    bound = llm.bind_tools(DECISION_SCHEMAS)
    response = bound.invoke([HumanMessage(content=prompt)])
    tool_calls = response.tool_calls or []
    if not tool_calls:
        trace.append("repair: model returned no tool call, defaulting to quarantine")
        return {
            "repair_tool": QuarantineRecordDecision.__name__,
            "repair_args": {"confidence": 0.0, "rationale": "model returned no tool call"},
            "confidence": 0.0,
            "destructive": False,
            "reasoning_trace": trace,
        }

    call = tool_calls[0]
    args = call.get("args", {})
    tool_name = call.get("name")
    confidence = _clamp(args.get("confidence", 0.0))
    rationale = args.get("rationale", "")
    trace.append(f"repair: model chose {tool_name} (confidence={confidence:.2f}) - {rationale}")
    return {
        "repair_tool": tool_name,
        "repair_args": args,
        "confidence": confidence,
        "destructive": tool_name in DESTRUCTIVE_DECISIONS,
        "reasoning_trace": trace,
    }


def supervisor_node(state: AgentState) -> dict:
    trace = list(state["reasoning_trace"])
    if state.get("destructive"):
        route = "escalate"
        trace.append("supervisor: destructive proposal, escalating regardless of confidence")
    elif state.get("repair_tool") == QuarantineRecordDecision.__name__:
        route = "quarantine"
        trace.append("supervisor: model chose to quarantine directly")
    elif state.get("repair_tool") in THRESHOLD_EXEMPT_DECISIONS:
        route = "apply"
        trace.append(
            f"supervisor: {state['repair_tool']} is non-mutating and self-verifying, "
            f"applying regardless of confidence {state.get('confidence', 0.0):.2f}"
        )
    elif state.get("confidence", 0.0) >= CONFIDENCE_THRESHOLD:
        route = "apply"
        trace.append(f"supervisor: confidence {state['confidence']:.2f} >= {CONFIDENCE_THRESHOLD}, auto-applying")
    else:
        route = "quarantine"
        trace.append(
            f"supervisor: confidence {state.get('confidence', 0.0):.2f} < {CONFIDENCE_THRESHOLD}, quarantining"
        )
    return {"route": route, "reasoning_trace": trace}


def _with_affected_count(message: str, count: int) -> str:
    return message if count <= 1 else f"{message} (affected {count} records)"


def _storage_record(state: AgentState) -> dict[str, Any]:
    return state.get("record") or {"_response_level_check": state["check"], "message": state["message"]}


def _quarantine(
    state: AgentState,
    session: Session,
    trace: list[str],
    *,
    resolution: str,
    proposed_action: str,
    records: list[dict[str, Any]] | None = None,
) -> dict:
    """`records` overrides the incident's own record group - used when a repair verified for
    some records but not others, so only the unverified ones are quarantined."""
    entity_type = EndpointName(state["entity_type"])
    group = records if records is not None else state.get("records") or []
    record = group[0] if group else _storage_record(state)
    additional_records = group[1:] if len(group) > 1 else None
    validation_errors = [{"check": state["check"], "field": state.get("field"), "msg": state["message"]}]
    repair_tool = state.get("repair_tool")
    proposed_fix = {"tool": repair_tool, "args": state.get("repair_args")} if repair_tool else None
    row = quarantine_record_tool(
        session,
        entity_type,
        record,
        validation_errors,
        reason=state["message"],
        confidence_score=state.get("confidence", 0.0),
        resolution=resolution,
        proposed_fix=proposed_fix,
        trace_id=state.get("trace_id"),
        additional_records=additional_records,
    )
    decision = "escalated" if resolution == "escalated" else "quarantined"
    trace.append(f"{proposed_action}: {resolution} ({row.record_count} record(s))")
    return {"decision": decision, "quarantine_id": row.id, "reasoning_trace": trace}


def apply_repair_node(state: AgentState, session: Session, fetch_fn: FetchFn) -> dict:
    trace = list(state["reasoning_trace"])
    entity_type = EndpointName(state["entity_type"])
    repair_tool = state["repair_tool"]
    args = state["repair_args"]
    confidence = state["confidence"]

    if repair_tool == RetryUpstreamCall.__name__:
        unresolved = retry_upstream_call(entity_type, fetch_fn, check=state.get("check"), field=state.get("field"))
        if unresolved is None:
            repository.write_audit_log(
                session,
                entity_type=entity_type,
                entity_id=None,
                detected_issue=state["message"],
                proposed_action="retry_upstream_call",
                resolution="auto_applied",
                confidence_score=confidence,
                trace_id=state.get("trace_id"),
            )
            trace.append("apply_repair: retry succeeded, the original failure is gone")
            return {"decision": "repaired", "reasoning_trace": trace}
        trace.append(f"apply_repair: retry did not resolve the issue ({unresolved}), quarantining instead")
        return _quarantine(
            state, session, trace, resolution="quarantined", proposed_action="retry_upstream_call_unverified"
        )

    if repair_tool == CoerceOrBackfillField.__name__:
        record = state.get("record")
        if record is None:
            trace.append(
                "apply_repair: model proposed a field fix but no specific record exists "
                "for this incident, quarantining instead"
            )
            return _quarantine(
                state, session, trace, resolution="quarantined", proposed_action="coerce_or_backfill_field_no_record"
            )
        # The fix is verified per record, not once for the group: a coercion that works on the
        # representative record can still fail on another, and those must not be counted as
        # repaired just because they shared a failure signature.
        group = state.get("records") or [record]
        verified: list[Any] = []
        unverified: list[dict[str, Any]] = []
        for candidate in group:
            repaired = coerce_or_backfill_field(
                candidate,
                field=args["field"],
                strategy=args["strategy"],
                coerce_to_type=args.get("coerce_to_type"),
                backfill_value=args.get("backfill_value"),
            )
            try:
                verified.append(repository.validate_record(entity_type, repaired))
            except ValidationError:
                unverified.append(candidate)

        for validated in verified:
            repository.insert_valid(session, entity_type, validated)
        if verified:
            # One audit row per decision, not per record - the decision is what a human
            # reviews, and the records themselves are already in the entity table.
            repository.write_audit_log(
                session,
                entity_type=entity_type,
                entity_id=getattr(verified[0], _NATURAL_KEY_FIELD[entity_type]),
                detected_issue=_with_affected_count(state["message"], len(verified)),
                proposed_action=f"coerce_or_backfill_field:{args['field']}",
                resolution="auto_applied",
                confidence_score=confidence,
                trace_id=state.get("trace_id"),
            )

        if not verified:
            trace.append("apply_repair: fix did not pass re-validation for any record, quarantining instead")
            return _quarantine(
                state,
                session,
                trace,
                resolution="quarantined",
                proposed_action=f"coerce_or_backfill_field:{args['field']}_unverified",
            )

        trace.append(f"apply_repair: fixed field {args['field']} on {len(verified)} record(s)")
        if unverified:
            result = _quarantine(
                state,
                session,
                trace,
                resolution="quarantined",
                proposed_action=f"coerce_or_backfill_field:{args['field']}_unverified",
                records=unverified,
            )
            # Partially repaired: report the outcome of the records that still need a human
            # rather than claiming the whole incident was fixed.
            result["reasoning_trace"].append(
                f"apply_repair: {len(unverified)} record(s) failed re-validation and were quarantined"
            )
            return result
        return {"decision": "repaired", "reasoning_trace": trace}

    trace.append(f"apply_repair: unrecognized repair_tool {repair_tool}, quarantining")
    return _quarantine(state, session, trace, resolution="quarantined", proposed_action="unrecognized_repair_tool")


def quarantine_node(state: AgentState, session: Session) -> dict:
    trace = list(state["reasoning_trace"])
    proposed_action = state.get("repair_tool") or "quarantine"
    return _quarantine(state, session, trace, resolution="quarantined", proposed_action=proposed_action)


def _escalation_reason(state: AgentState) -> str:
    if state.get("destructive"):
        return "destructive proposal - never auto-applied, at any confidence"
    if state.get("repair_tool") is None:
        return f"repair attempts reached the cap of {MAX_REPAIR_ATTEMPTS} without resolving the incident"
    return "supervisor routed to escalate"


def escalate_node(state: AgentState, session: Session, notifier: Notifier) -> dict:
    trace = list(state["reasoning_trace"])
    proposed_action = state.get("repair_tool") or "monitor_attempt_cap_exceeded"
    result = _quarantine(state, session, trace, resolution="escalated", proposed_action=proposed_action)
    notifier.send(
        EscalationNotification(
            quarantine_id=result["quarantine_id"],
            entity_type=state["entity_type"],
            natural_key=state.get("natural_key"),
            record_count=max(1, state.get("affected_count", 1)),
            failure_category=state["failure_category"],
            check=state["check"],
            field=state.get("field"),
            message=state["message"],
            proposed_action=state.get("repair_tool"),
            proposed_args=state.get("repair_args"),
            confidence=state.get("confidence", 0.0),
            escalation_reason=_escalation_reason(state),
            trace_id=state.get("trace_id"),
        )
    )
    result["reasoning_trace"].append(f"escalate: notified human, review at /approvals/{result['quarantine_id']}")
    return result
