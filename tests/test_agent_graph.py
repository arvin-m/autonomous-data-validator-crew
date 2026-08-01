import time

from sqlalchemy import select

from app.agent_service.graph.builder import build_graph
from app.agent_service.graph.decisions import (
    DESTRUCTIVE_DECISIONS,
    THRESHOLD_EXEMPT_DECISIONS,
    CoerceOrBackfillField,
    ProposeSchemaChange,
    QuarantineRecordDecision,
    RetryUpstreamCall,
)
from app.agent_service.graph.nodes import CONFIDENCE_THRESHOLD, _clamp, supervisor_node
from app.agent_service.runner import build_incidents
from app.mock_api.faults import EndpointName, FaultType
from app.storage.models import AuditLog, Quarantine
from app.validation.service import validate, validate_response_health
from tests.agent_fakes import FakeToolCallingModel, tool_call
from tests.helpers import inject_fault

_UPSTREAM_INSTABILITY_TIMEOUT_THRESHOLD = 1.0


def _test_fetch_fn(client):
    def fetch(entity_type: EndpointName):
        start = time.perf_counter()
        response = client.get(f"/{entity_type.value}")
        elapsed = time.perf_counter() - start
        return response.status_code, elapsed, response.content

    return fetch


def _first_record_incident(client, entity_type: EndpointName):
    response = client.get(f"/{entity_type.value}")
    records = response.json()
    result = validate(entity_type, records)
    incidents = build_incidents(entity_type, records, result)
    assert incidents, "expected at least one incident from this fault"
    return incidents[0]


# --- Full monitor -> validate -> repair/escalate path, one per failure category ---


def test_schema_drift_add_field_escalates(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    incident = _first_record_incident(client, entity_type)
    assert incident["failure_category"] == "schema_drift"

    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    ProposeSchemaChange.__name__,
                    {
                        "proposed_change": "accept discount_code as a new field",
                        "confidence": 0.95,
                        "rationale": "looks like an intentional new field",
                    },
                )
            ]
        ]
    )
    graph = build_graph(llm, db_session, _test_fetch_fn(client))
    final_state = graph.invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "escalated"
    [entry] = db_session.execute(select(AuditLog)).scalars().all()
    assert entry.resolution == "escalated"
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert quarantined.entity_type == "orders"


def test_data_quality_null_storm_auto_repairs(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.NULL_STORM.value, {"field": "payment_method", "rate": 1.0})
    incident = _first_record_incident(client, entity_type)
    assert incident["failure_category"] == "data_quality"
    assert incident["record"] is not None

    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    CoerceOrBackfillField.__name__,
                    {
                        "field": "payment_method",
                        "strategy": "backfill_default",
                        "backfill_value": "unknown",
                        "confidence": 0.9,
                        "rationale": "safe default for a missing payment method",
                    },
                )
            ]
        ]
    )
    graph = build_graph(llm, db_session, _test_fetch_fn(client))
    final_state = graph.invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "repaired"
    [entry] = db_session.execute(select(AuditLog)).scalars().all()
    assert entry.resolution == "auto_applied"
    assert db_session.execute(select(Quarantine)).scalars().all() == []


def test_upstream_instability_http_error_retries_successfully(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.HTTP_ERROR.value)

    start = time.perf_counter()
    response = client.get(f"/{entity_type.value}")
    elapsed = time.perf_counter() - start
    health = validate_response_health(
        response.status_code, elapsed, response.content, timeout_threshold=_UPSTREAM_INSTABILITY_TIMEOUT_THRESHOLD
    )
    assert health is not None
    assert health.category.value == "upstream_instability"

    client.post("/admin/reset-faults")  # so the graph's own retry inside apply_repair succeeds

    incident = {
        "entity_type": entity_type.value,
        "natural_key": None,
        "record": None,
        "failure_category": health.category.value,
        "check": health.check,
        "field": None,
        "message": health.message,
        "prior_attempts": 0,
        "messages": [],
        "reasoning_trace": [],
    }

    llm = FakeToolCallingModel(
        tool_calls=[[tool_call(RetryUpstreamCall.__name__, {"confidence": 0.9, "rationale": "looks transient"})]]
    )
    graph = build_graph(llm, db_session, _test_fetch_fn(client))
    final_state = graph.invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "repaired"
    [entry] = db_session.execute(select(AuditLog)).scalars().all()
    assert entry.resolution == "auto_applied"
    assert entry.proposed_action == "retry_upstream_call"


# --- Narrow unit tests on supervisor_node's routing (the structural guarantee) ---


def _state(**overrides):
    base = {"destructive": False, "confidence": 0.0, "repair_tool": None, "reasoning_trace": []}
    base.update(overrides)
    return base


def test_supervisor_destructive_always_escalates_regardless_of_confidence():
    state = _state(destructive=True, confidence=0.99, repair_tool=ProposeSchemaChange.__name__)
    assert supervisor_node(state)["route"] == "escalate"


def test_supervisor_confidence_at_threshold_auto_applies():
    state = _state(confidence=CONFIDENCE_THRESHOLD, repair_tool=CoerceOrBackfillField.__name__)
    assert supervisor_node(state)["route"] == "apply"


def test_supervisor_confidence_just_below_threshold_quarantines():
    state = _state(confidence=CONFIDENCE_THRESHOLD - 0.01, repair_tool=CoerceOrBackfillField.__name__)
    assert supervisor_node(state)["route"] == "quarantine"


def test_supervisor_model_choosing_quarantine_directly_even_with_high_confidence():
    state = _state(confidence=0.99, repair_tool=QuarantineRecordDecision.__name__)
    assert supervisor_node(state)["route"] == "quarantine"


def test_supervisor_applies_a_retry_below_the_threshold():
    """A retry mutates nothing and is verified before it can be called a repair, so gating it
    on confidence only drops the batch: a response-level incident has no record to quarantine.
    """
    state = _state(confidence=0.01, repair_tool=RetryUpstreamCall.__name__)
    assert supervisor_node(state)["route"] == "apply"


def test_threshold_exemption_does_not_extend_to_mutating_or_destructive_decisions():
    assert RetryUpstreamCall.__name__ in THRESHOLD_EXEMPT_DECISIONS
    assert not THRESHOLD_EXEMPT_DECISIONS & DESTRUCTIVE_DECISIONS
    for tool in (CoerceOrBackfillField, ProposeSchemaChange):
        assert tool.__name__ not in THRESHOLD_EXEMPT_DECISIONS

    # The exemption is a branch in the same router, so prove it did not open a path for the
    # one decision that must never auto-apply.
    state = _state(destructive=True, confidence=0.0, repair_tool=ProposeSchemaChange.__name__)
    assert supervisor_node(state)["route"] == "escalate"


def test_clamp_keeps_out_of_range_confidence_within_bounds():
    assert _clamp(1.5) == 1.0
    assert _clamp(-0.5) == 0.0
    assert _clamp("not-a-number") == 0.0
