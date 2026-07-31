import logging
import time

from sqlalchemy import select

from app.agent_service.graph.builder import build_graph
from app.agent_service.graph.decisions import CoerceOrBackfillField, ProposeSchemaChange
from app.agent_service.graph.nodes import MAX_REPAIR_ATTEMPTS
from app.agent_service.notifications import ConsoleNotifier, EscalationNotification
from app.agent_service.runner import build_incidents
from app.mock_api.faults import EndpointName, FaultType
from app.storage.models import Quarantine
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


def _first_record_incident(client, entity_type: EndpointName):
    records = client.get(f"/{entity_type.value}").json()
    incidents = build_incidents(entity_type, records, validate(entity_type, records))
    assert incidents, "expected at least one incident from this fault"
    return incidents[0]


def test_destructive_escalation_sends_exactly_one_notification(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    incident = _first_record_incident(client, entity_type)
    incident["trace_id"] = "trace-abc"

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
    notifier = RecordingNotifier()
    final_state = build_graph(llm, db_session, _test_fetch_fn(client), notifier).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "escalated"
    [sent] = notifier.sent
    [quarantined] = db_session.execute(select(Quarantine)).scalars().all()
    assert sent.quarantine_id == quarantined.id
    assert sent.entity_type == "orders"
    assert sent.failure_category == "schema_drift"
    assert sent.proposed_action == ProposeSchemaChange.__name__
    assert sent.proposed_args["proposed_change"] == "accept discount_code as a new field"
    assert sent.confidence == 0.95
    assert "destructive" in sent.escalation_reason
    assert sent.trace_id == "trace-abc"
    assert sent.approval_endpoint == f"POST /approvals/{quarantined.id}/approve"


def test_attempt_cap_escalation_notifies_without_a_repair_proposal(client, db_session):
    incident = {
        "entity_type": EndpointName.ORDERS.value,
        "natural_key": "ORD-1",
        "record": {"order_id": "ORD-1"},
        "failure_category": "data_quality",
        "check": "structural",
        "field": "total_amount",
        "message": "still failing after repeated repair attempts",
        "prior_attempts": MAX_REPAIR_ATTEMPTS,
        "messages": [],
        "reasoning_trace": [],
    }
    llm = FakeToolCallingModel(tool_calls=[[]])
    notifier = RecordingNotifier()
    final_state = build_graph(llm, db_session, _test_fetch_fn(client), notifier).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "escalated"
    [sent] = notifier.sent
    assert sent.proposed_action is None
    assert f"cap of {MAX_REPAIR_ATTEMPTS}" in sent.escalation_reason
    assert sent.field == "total_amount"


def test_low_confidence_quarantine_sends_no_notification(client, db_session):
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
    notifier = RecordingNotifier()
    final_state = build_graph(llm, db_session, _test_fetch_fn(client), notifier).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "quarantined"
    assert notifier.sent == []


def test_auto_applied_repair_sends_no_notification(client, db_session):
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
                        "confidence": 0.9,
                        "rationale": "safe default for a missing payment method",
                    },
                )
            ]
        ]
    )
    notifier = RecordingNotifier()
    final_state = build_graph(llm, db_session, _test_fetch_fn(client), notifier).invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "repaired"
    assert notifier.sent == []


def test_console_notifier_renders_an_actionable_payload(caplog):
    notification = EscalationNotification(
        quarantine_id=12,
        entity_type="orders",
        natural_key="ORD-1",
        record_count=1,
        failure_category="schema_drift",
        check="structural",
        field="discount_code",
        message="unexpected field discount_code",
        proposed_action=ProposeSchemaChange.__name__,
        proposed_args={"proposed_change": "accept discount_code"},
        confidence=0.95,
        escalation_reason="destructive proposal - never auto-applied, at any confidence",
        trace_id="trace-abc",
    )
    with caplog.at_level(logging.WARNING, logger="app.agent_service.notifications"):
        ConsoleNotifier().send(notification)

    [record] = caplog.records
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    for expected in [
        "ESCALATION #12",
        "orders/ORD-1",
        "schema_drift",
        "discount_code",
        "confidence 0.95",
        "destructive proposal",
        "POST /approvals/12/approve",
        "trace-abc",
    ]:
        assert expected in message


def test_notification_as_dict_is_serializable_for_a_webhook_channel():
    notification = EscalationNotification(
        quarantine_id=7,
        entity_type="inventory",
        natural_key="SKU-9",
        record_count=3,
        failure_category="data_quality",
        check="null_rate",
        field="quantity",
        message="null rate above threshold",
        proposed_action=None,
        proposed_args=None,
        confidence=0.0,
        escalation_reason="supervisor routed to escalate",
        trace_id=None,
    )
    payload = notification.as_dict()
    assert payload["quarantine_id"] == 7
    assert payload["approval_endpoint"] == "POST /approvals/7/approve"
    assert payload["proposed_args"] is None
