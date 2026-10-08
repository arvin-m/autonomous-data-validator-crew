import time

import pytest
from sqlalchemy import select

from app.agent_service import approvals
from app.agent_service.graph.builder import build_graph
from app.agent_service.graph.decisions import CoerceOrBackfillField, ProposeSchemaChange, RetryUpstreamCall
from app.agent_service.graph.nodes import apply_repair_node
from app.agent_service.runner import build_incidents
from app.mock_api.faults import EndpointName, FaultType
from app.storage import repository
from app.storage.models import AuditLog, Order, Quarantine, SchemaOverride
from app.validation.service import validate
from tests.agent_fakes import FakeToolCallingModel, tool_call
from tests.helpers import inject_fault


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


def _run_graph(client, db_session, incident, llm):
    graph = build_graph(llm, db_session, _test_fetch_fn(client))
    final_state = graph.invoke(incident)
    db_session.commit()
    return final_state


# --- Destructive proposals never auto-apply, even at full confidence ---


def test_destructive_proposal_at_full_confidence_still_escalates(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    incident = _first_record_incident(client, entity_type)

    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    ProposeSchemaChange.__name__,
                    {
                        "proposed_change": "accept discount_code as a new field",
                        "confidence": 1.0,
                        "rationale": "certain this is intentional",
                    },
                )
            ]
        ]
    )
    final_state = _run_graph(client, db_session, incident, llm)

    assert final_state["decision"] == "escalated"
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert quarantined.approval_status == "pending"
    assert quarantined.proposed_fix["tool"] == ProposeSchemaChange.__name__


def test_apply_repair_node_has_no_path_for_a_destructive_tool(client, db_session):
    """Tries to force it: call apply_repair_node directly with a destructive repair_tool,
    bypassing supervisor's routing entirely. There is still no executor that applies it."""
    state = {
        "entity_type": EndpointName.ORDERS.value,
        "record": {"order_id": "o1", "discount_code": "SAVE10"},
        "check": "extra_forbidden",
        "field": "discount_code",
        "message": "extra field",
        "repair_tool": ProposeSchemaChange.__name__,
        "repair_args": {"proposed_change": "x", "confidence": 1.0, "rationale": "x"},
        "confidence": 1.0,
        "reasoning_trace": [],
    }
    result = apply_repair_node(state, session=db_session, fetch_fn=_test_fetch_fn(client))
    db_session.commit()

    assert result["decision"] == "quarantined"
    assert db_session.execute(select(Order)).scalars().all() == []


# --- Low-confidence non-destructive proposals escalate to the approval queue ---


def test_low_confidence_non_destructive_proposal_is_queued_not_applied(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.NULL_STORM.value, {"field": "payment_method", "rate": 1.0})
    incident = _first_record_incident(client, entity_type)

    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    CoerceOrBackfillField.__name__,
                    {
                        "field": "payment_method",
                        "strategy": "backfill_default",
                        "backfill_value": "unknown",
                        "confidence": 0.3,
                        "rationale": "not sure this default is right",
                    },
                )
            ]
        ]
    )
    final_state = _run_graph(client, db_session, incident, llm)

    assert final_state["decision"] == "quarantined"
    assert db_session.execute(select(Order)).scalars().all() == []
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert quarantined.approval_status == "pending"


# --- The approval interface itself ---


def _quarantine_low_confidence_backfill(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.NULL_STORM.value, {"field": "payment_method", "rate": 1.0})
    incident = _first_record_incident(client, entity_type)
    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    CoerceOrBackfillField.__name__,
                    {
                        "field": "payment_method",
                        "strategy": "backfill_default",
                        "backfill_value": "unknown",
                        "confidence": 0.3,
                        "rationale": "ambiguous default",
                    },
                )
            ]
        ]
    )
    _run_graph(client, db_session, incident, llm)
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    return quarantined.id


def test_approving_a_quarantined_proposal_applies_it_and_logs(client, db_session):
    quarantine_id = _quarantine_low_confidence_backfill(client, db_session)

    row = approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)
    db_session.commit()

    assert row.approval_status == "approved"
    # The incident covers every record that failed identically, so approving it applies the
    # fix to the whole group, not just the representative record.
    orders = db_session.execute(select(Order)).scalars().all()
    assert len(orders) == row.record_count > 1
    assert all(order.payment_method == "unknown" for order in orders)
    entries = db_session.execute(select(AuditLog).order_by(AuditLog.id.desc())).scalars().all()
    assert entries[0].resolution == "approved_applied"


def test_rejecting_a_quarantined_proposal_makes_no_data_change(client, db_session):
    quarantine_id = _quarantine_low_confidence_backfill(client, db_session)

    row = approvals.reject(db_session, quarantine_id, reviewer_note="not a safe default here")
    db_session.commit()

    assert row.approval_status == "rejected"
    assert db_session.execute(select(Order)).scalars().all() == []
    entries = db_session.execute(select(AuditLog).order_by(AuditLog.id.desc())).scalars().all()
    assert entries[0].resolution == "rejected"


def test_approving_an_already_reviewed_quarantine_raises(client, db_session):
    quarantine_id = _quarantine_low_confidence_backfill(client, db_session)
    approvals.reject(db_session, quarantine_id)
    db_session.commit()

    with pytest.raises(approvals.AlreadyReviewedError):
        approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)


def test_approving_an_unknown_quarantine_id_raises(client, db_session):
    with pytest.raises(approvals.QuarantineNotFoundError):
        approvals.approve(db_session, _test_fetch_fn(client), 999999)


def _quarantine_retry_proposal(db_session, check="http_error", field=None, message="upstream returned status 503"):
    row = repository.quarantine_record(
        db_session,
        EndpointName.ORDERS,
        {"_response_level_check": check, "message": message},
        [{"check": check, "field": field, "msg": message}],
        reason=message,
        resolution="quarantined",
        proposed_fix={"tool": RetryUpstreamCall.__name__, "args": {"confidence": 0.9, "rationale": "transient"}},
    )
    db_session.commit()
    return row.id


def test_approving_a_retry_while_the_upstream_still_fails_is_not_verified(client, db_session):
    quarantine_id = _quarantine_retry_proposal(db_session)
    inject_fault(client, EndpointName.ORDERS.value, FaultType.HTTP_ERROR.value)

    with pytest.raises(approvals.FixNotVerifiedError, match="upstream returned status 503"):
        approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)
    db_session.rollback()

    assert db_session.get(Quarantine, quarantine_id).approval_status == "pending"


def test_approving_a_retry_after_the_upstream_recovers_applies_it(client, db_session):
    quarantine_id = _quarantine_retry_proposal(db_session)

    row = approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)
    db_session.commit()

    assert row.approval_status == "approved"
    entries = db_session.execute(select(AuditLog).order_by(AuditLog.id.desc())).scalars().all()
    assert entries[0].resolution == "approved_applied"


def test_approving_a_retry_ignores_failures_unrelated_to_the_incident(client, db_session):
    quarantine_id = _quarantine_retry_proposal(db_session)
    inject_fault(client, EndpointName.ORDERS.value, FaultType.OUT_OF_RANGE.value, {"rate": 1.0})

    row = approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)
    db_session.commit()

    assert row.approval_status == "approved"


def test_approving_a_retry_reports_the_original_failure_when_it_persists(client, db_session):
    quarantine_id = _quarantine_retry_proposal(
        db_session, check="out_of_range", field="total_amount", message="out_of_range violated on field 'total_amount'"
    )
    inject_fault(client, EndpointName.ORDERS.value, FaultType.NULL_STORM.value, {"rate": 1.0})
    inject_fault(client, EndpointName.ORDERS.value, FaultType.OUT_OF_RANGE.value, {"rate": 1.0})

    with pytest.raises(approvals.FixNotVerifiedError, match="out_of_range violated on field 'total_amount'"):
        approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)


# --- Full schema-change round trip: propose -> escalate -> approve -> apply -> rollback ---


def test_schema_change_approval_and_rollback_roundtrip(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    incident = _first_record_incident(client, entity_type)

    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    ProposeSchemaChange.__name__,
                    {
                        "proposed_change": "accept discount_code as a new field",
                        "confidence": 0.95,
                        "rationale": "looks intentional",
                    },
                )
            ]
        ]
    )
    _run_graph(client, db_session, incident, llm)
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert quarantined.approval_status == "pending"

    approved = approvals.approve(db_session, _test_fetch_fn(client), quarantined.id)
    db_session.commit()

    assert approved.approval_status == "approved"
    orders = db_session.execute(select(Order)).scalars().all()
    assert len(orders) == approved.record_count > 1
    [override] = db_session.execute(select(SchemaOverride)).scalars().all()
    assert override.is_active is True
    assert override.field_name == "discount_code"

    rolled_back = approvals.rollback_schema_override(db_session, quarantined.id)
    db_session.commit()

    db_session.refresh(override)
    assert override.is_active is False
    assert override.rolled_back_at is not None
    # Rollback reverses acceptance of future drift, not the already-applied records.
    assert db_session.execute(select(Order)).scalars().all() == orders
    entries = db_session.execute(select(AuditLog).order_by(AuditLog.id.desc())).scalars().all()
    assert entries[0].resolution == "rolled_back"
    assert rolled_back.approval_status == "approved"


def test_rollback_without_an_approved_schema_change_raises(client, db_session):
    quarantine_id = _quarantine_low_confidence_backfill(client, db_session)
    approvals.approve(db_session, _test_fetch_fn(client), quarantine_id)
    db_session.commit()

    with pytest.raises(approvals.NoActiveOverrideError):
        approvals.rollback_schema_override(db_session, quarantine_id)
