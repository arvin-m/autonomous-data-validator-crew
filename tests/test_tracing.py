from sqlalchemy import select

from app.agent_service.graph.builder import build_graph
from app.agent_service.graph.decisions import CoerceOrBackfillField, ProposeSchemaChange
from app.agent_service.tracing import invoke_config, new_trace_id
from app.mock_api.faults import EndpointName, FaultType
from app.storage.models import AuditLog
from tests.agent_fakes import FakeToolCallingModel, tool_call
from tests.helpers import inject_fault
from tests.test_agent_graph import _first_record_incident, _test_fetch_fn


def test_new_trace_id_returns_a_distinct_uuid_each_call():
    assert new_trace_id() != new_trace_id()


def test_invoke_config_tags_entity_type_and_failure_category():
    trace_id = new_trace_id()
    config = invoke_config(trace_id, "orders", "schema_drift")
    assert str(config["run_id"]) == trace_id
    assert "entity_type:orders" in config["tags"]
    assert "failure_category:schema_drift" in config["tags"]
    assert config["metadata"] == {"entity_type": "orders", "failure_category": "schema_drift"}


def test_graph_invoke_with_trace_id_persists_it_on_the_audit_log(client, db_session):
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.ADD_FIELD.value)
    incident = _first_record_incident(client, entity_type)

    trace_id = new_trace_id()
    incident["trace_id"] = trace_id
    config = invoke_config(trace_id, incident["entity_type"], incident["failure_category"])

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
    graph.invoke(incident, config=config)
    db_session.commit()

    [entry] = db_session.execute(select(AuditLog)).scalars().all()
    assert entry.trace_id == trace_id


def test_graph_invoke_without_a_trace_id_leaves_the_audit_log_trace_id_null(client, db_session):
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
    graph = build_graph(llm, db_session, _test_fetch_fn(client))
    graph.invoke(incident)
    db_session.commit()

    [entry] = db_session.execute(select(AuditLog)).scalars().all()
    assert entry.trace_id is None
