"""A retry only counts as a repair if the failure that prompted it is actually gone.

The regression these guard against: verification used to check nothing but HTTP response
health. A retry chosen for a data-quality problem therefore always "succeeded" - the upstream
returns 200 with exactly the same bad data - so the incident was reported as repaired while the
batch was silently dropped and nothing was ingested.
"""

import time

from sqlalchemy import select

from app.agent_service.graph.builder import build_graph
from app.agent_service.graph.decisions import RetryUpstreamCall
from app.agent_service.graph.tools import retry_upstream_call
from app.agent_service.runner import build_incidents
from app.mock_api.faults import EndpointName, FaultType
from app.storage.models import AuditLog, Quarantine
from app.validation.service import validate
from tests.agent_fakes import FakeToolCallingModel, tool_call
from tests.helpers import inject_fault


def _fetch_fn(client):
    def fetch(entity_type: EndpointName):
        start = time.perf_counter()
        response = client.get(f"/{entity_type.value}")
        return response.status_code, time.perf_counter() - start, response.content

    return fetch


def _retry_model():
    return FakeToolCallingModel(
        tool_calls=[[tool_call(RetryUpstreamCall.__name__, {"confidence": 0.9, "rationale": "looks transient"})]]
    )


def _first_incident(client, entity_type: EndpointName):
    records = client.get(f"/{entity_type.value}").json()
    incidents = build_incidents(entity_type, records, validate(entity_type, records))
    assert incidents, "expected the injected fault to produce an incident"
    return incidents[0]


# --- The executor, in isolation ---


def test_retry_reports_unresolved_when_the_data_problem_persists(client):
    """The upstream is healthy on retry, but still serving the same out-of-range values."""
    inject_fault(client, EndpointName.ORDERS.value, FaultType.OUT_OF_RANGE.value)

    unresolved = retry_upstream_call(EndpointName.ORDERS, _fetch_fn(client), check="structural", field="total_amount")

    assert unresolved is not None, "a healthy response is not evidence the data problem is fixed"
    assert "still fails validation" in unresolved


def test_retry_reports_resolved_once_a_transient_response_fault_clears(client):
    client.post(
        "/admin/inject-fault",
        json={"endpoint": "orders", "fault_type": "http_error", "params": {}, "expires_after": 1},
    )
    client.get("/orders")  # consume the fault, as the failing fetch would have

    assert retry_upstream_call(EndpointName.ORDERS, _fetch_fn(client), check="http_error") is None


def test_retry_reports_unresolved_while_a_response_fault_persists(client):
    inject_fault(client, EndpointName.ORDERS.value, FaultType.HTTP_ERROR.value)

    unresolved = retry_upstream_call(EndpointName.ORDERS, _fetch_fn(client), check="http_error")

    assert unresolved is not None
    assert "503" in unresolved


def test_retry_on_healthy_data_reports_resolved(client):
    assert retry_upstream_call(EndpointName.ORDERS, _fetch_fn(client), check="structural", field="total_amount") is None


# --- The same thing through the graph, which is where it actually bit ---


def test_graph_does_not_report_a_repair_when_a_retry_leaves_the_data_broken(client, db_session):
    """The exact shape of the original bug: model picks a retry for a data-quality incident."""
    entity_type = EndpointName.ORDERS
    inject_fault(client, entity_type.value, FaultType.OUT_OF_RANGE.value)
    incident = _first_incident(client, entity_type)

    graph = build_graph(_retry_model(), db_session, _fetch_fn(client))
    final_state = graph.invoke(incident)
    db_session.commit()

    assert final_state["decision"] != "repaired", "a retry that fixed nothing must never report success"
    assert final_state["decision"] == "quarantined"
    assert db_session.execute(select(Quarantine)).scalars().all(), "the record must be preserved, not dropped"
    resolutions = {e.resolution for e in db_session.execute(select(AuditLog)).scalars().all()}
    assert "auto_applied" not in resolutions


def test_graph_reports_a_repair_when_the_retry_genuinely_clears_the_fault(client, db_session):
    entity_type = EndpointName.ORDERS
    client.post(
        "/admin/inject-fault",
        json={"endpoint": "orders", "fault_type": "http_error", "params": {}, "expires_after": 1},
    )
    status_code, _, _ = _fetch_fn(client)(entity_type)
    assert status_code == 503

    incident = {
        "entity_type": entity_type.value,
        "natural_key": None,
        "record": None,
        "records": [],
        "affected_count": 0,
        "failure_category": "upstream_instability",
        "check": "http_error",
        "field": None,
        "message": "upstream returned status 503",
        "prior_attempts": 0,
        "messages": [],
        "reasoning_trace": [],
    }

    graph = build_graph(_retry_model(), db_session, _fetch_fn(client))
    final_state = graph.invoke(incident)
    db_session.commit()

    assert final_state["decision"] == "repaired"
