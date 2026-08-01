"""One upstream failure is one incident, one LLM call, one approval.

The regression this guards against was invisible to the other agent-graph tests because each of
those drives exactly one incident: a single injected `add_field` fault produced 200 separate
incidents, 200 sequential model calls, and 200 identical pending approvals.
"""

import time

from sqlalchemy import select

from app.agent_service.graph.builder import build_graph
from app.agent_service.graph.decisions import CoerceOrBackfillField, ProposeSchemaChange
from app.agent_service.runner import build_incidents
from app.mock_api.faults import EndpointName, FaultType
from app.storage.models import AuditLog, Order, Quarantine
from app.validation.service import validate
from tests.agent_fakes import FakeToolCallingModel, RecordingNotifier, tool_call
from tests.helpers import inject_fault


def _test_fetch_fn(client):
    def fetch(entity_type: EndpointName):
        start = time.perf_counter()
        response = client.get(f"/{entity_type.value}")
        elapsed = time.perf_counter() - start
        return response.status_code, elapsed, response.content

    return fetch


def _incidents(client, entity_type: EndpointName):
    records = client.get(f"/{entity_type.value}").json()
    return records, build_incidents(entity_type, records, validate(entity_type, records))


def _record_incidents(client, entity_type: EndpointName):
    """Record-level incidents only. A null storm also raises a batch-level Great Expectations
    null-rate finding, which is already one-per-batch and is not what grouping is about."""
    records, incidents = _incidents(client, entity_type)
    return records, [i for i in incidents if i["check"] == "structural"]


def test_batch_wide_schema_drift_collapses_to_one_incident(client):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    records, incidents = _incidents(client, entity_type)

    assert len(incidents) == 1, "a single upstream schema change must not fan out per record"
    [incident] = incidents
    assert incident["affected_count"] == len(records) > 1
    assert len(incident["records"]) == incident["affected_count"]
    assert incident["record"] is incident["records"][0], "first record is the representative"


def test_distinct_failures_stay_separate_incidents(client):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.NULL_STORM.value, {"field": "payment_method", "rate": 1.0})
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    _, incidents = _incidents(client, entity_type)

    signatures = {(i["failure_category"], i["check"], i["field"], i["message"]) for i in incidents}
    assert len(signatures) == len(incidents) > 1, "grouping must not merge unrelated failures"


def test_grouped_escalation_writes_one_row_and_one_notification(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    _, incidents = _incidents(client, entity_type)
    [incident] = incidents

    llm = FakeToolCallingModel(
        tool_calls=[
            [
                tool_call(
                    ProposeSchemaChange.__name__,
                    {"proposed_change": "accept discount_code", "confidence": 0.95, "rationale": "intentional"},
                )
            ]
        ]
    )
    notifier = RecordingNotifier()
    final_state = build_graph(llm, db_session, _test_fetch_fn(client), notifier).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "escalated"
    assert llm.index == 1, "exactly one model call for the whole batch"
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert quarantined.record_count == incident["affected_count"]
    assert len(quarantined.additional_records) == quarantined.record_count - 1
    [sent] = notifier.sent
    assert sent.record_count == quarantined.record_count
    assert "more record(s) with the same failure" in sent.render()


def test_grouped_repair_inserts_every_record_and_logs_one_decision(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.NULL_STORM.value, {"field": "payment_method", "rate": 1.0})
    _, incidents = _record_incidents(client, entity_type)
    [incident] = incidents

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
                        "rationale": "safe default",
                    },
                )
            ]
        ]
    )
    final_state = build_graph(llm, db_session, _test_fetch_fn(client)).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "repaired"
    orders = db_session.execute(select(Order)).scalars().all()
    assert len(orders) == incident["affected_count"] > 1
    assert all(order.payment_method == "unknown" for order in orders)
    # One decision, one audit row - not one per record.
    [entry] = db_session.execute(select(AuditLog)).scalars().all()
    assert entry.resolution == "auto_applied"
    assert f"affected {len(orders)} records" in entry.detected_issue


def test_records_that_fail_reverification_are_not_counted_as_repaired(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.NULL_STORM.value, {"field": "payment_method", "rate": 1.0})
    _, incidents = _record_incidents(client, entity_type)
    [incident] = incidents
    # Break one record in a way the proposed backfill cannot fix, so the group splits.
    incident["records"][1]["total_amount"] = "not-a-number"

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
                        "rationale": "safe default",
                    },
                )
            ]
        ]
    )
    final_state = build_graph(llm, db_session, _test_fetch_fn(client)).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "quarantined", "a partial repair must not report success"
    orders = db_session.execute(select(Order)).scalars().all()
    assert len(orders) == incident["affected_count"] - 1
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert quarantined.record_count == 1
    assert quarantined.raw_record["total_amount"] == "not-a-number"
