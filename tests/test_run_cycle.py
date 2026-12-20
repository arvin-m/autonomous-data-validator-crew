"""run_cycle end to end: what is stored, updated, and left alone."""

import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.agent_service import approvals, runner
from app.agent_service.graph.tools import retry_upstream_call
from app.harness.fake_model import ScriptedToolCallingModel
from app.mock_api.faults import EndpointName, FaultType
from app.storage import repository
from app.storage.models import Customer, Inventory, Order, OrderLineItem, Quarantine
from tests.helpers import inject_fault

NOTHING = {"repaired": 0, "quarantined": 0, "escalated": 0}
MODELS = {EndpointName.CUSTOMERS: Customer, EndpointName.INVENTORY: Inventory, EndpointName.ORDERS: Order}


@pytest.fixture
def fetch(client):
    def _fetch(entity_type: EndpointName):
        start = time.perf_counter()
        response = client.get(f"/{entity_type.value}")
        return response.status_code, time.perf_counter() - start, response.content

    return _fetch


@pytest.fixture
def cycle(fetch, db_session, monkeypatch):
    @contextmanager
    def scope():
        yield db_session
        db_session.commit()

    monkeypatch.setattr(runner, "session_scope", scope)
    monkeypatch.setattr(runner, "fetch_records", fetch)
    return lambda entity_type=EndpointName.ORDERS: runner.run_cycle(entity_type, ScriptedToolCallingModel())


def _count(session, model) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


@pytest.mark.parametrize("entity_type", list(EndpointName))
def test_healthy_batch_is_stored(client, db_session, cycle, entity_type):
    assert cycle(entity_type) == NOTHING
    assert _count(db_session, MODELS[entity_type]) == len(client.get(f"/{entity_type.value}").json())


def test_repeated_batch_updates_rows_without_duplicating_line_items(db_session, cycle):
    cycle()
    orders, items = _count(db_session, Order), _count(db_session, OrderLineItem)
    order = db_session.execute(select(Order).limit(1)).scalar_one()
    order_id, amount = order.order_id, order.total_amount
    order.total_amount = -1.0
    db_session.commit()

    cycle()

    assert (_count(db_session, Order), _count(db_session, OrderLineItem)) == (orders, items)
    assert db_session.get(Order, order_id).total_amount == amount


def test_only_unflagged_records_of_a_mixed_batch_are_stored(client, db_session, cycle):
    inject_fault(client, "orders", FaultType.OUT_OF_RANGE.value)
    assert cycle()["quarantined"] == 1
    amounts = db_session.execute(select(Order.total_amount)).scalars().all()
    assert 0 < len(amounts) < 200
    assert min(amounts) >= 0


def test_no_copy_of_a_duplicated_record_is_stored(client, db_session, cycle):
    inject_fault(client, "orders", FaultType.DUPLICATES.value)
    cycle()
    assert 197 <= _count(db_session, Order) < 200


def test_repair_updates_records_that_are_already_stored(client, db_session, cycle):
    cycle()
    inject_fault(client, "orders", FaultType.TYPE_CHANGE.value)
    assert cycle() == {**NOTHING, "repaired": 1}
    assert _count(db_session, Order) == 200


def test_batch_is_loaded_after_a_successful_retry(client, db_session, cycle):
    client.post("/admin/inject-fault", json={"endpoint": "orders", "fault_type": "http_error", "expires_after": 1})
    assert cycle() == {**NOTHING, "repaired": 1}
    assert _count(db_session, Order) == 200


def test_nothing_is_stored_while_the_upstream_is_down(client, db_session, cycle):
    inject_fault(client, "orders", FaultType.HTTP_ERROR.value)
    assert cycle() == {**NOTHING, "quarantined": 1}
    assert _count(db_session, Order) == 0


@pytest.mark.parametrize(("loaded_after_review_item", "expected_kept"), [(True, True), (False, False)])
def test_approval_does_not_replace_newer_data(
    client, db_session, cycle, fetch, loaded_after_review_item, expected_kept
):
    inject_fault(client, "orders", FaultType.ADD_FIELD.value)
    cycle()
    client.post("/admin/reset-faults")
    cycle()
    item = db_session.execute(select(Quarantine)).scalar_one()
    order = db_session.get(Order, item.raw_record["order_id"])
    order.payment_method = "changed"
    offset = timedelta(hours=1 if loaded_after_review_item else -1)
    order.loaded_at = datetime.now(UTC) + offset
    db_session.commit()

    approvals.approve(db_session, fetch, item.id)
    db_session.commit()

    db_session.refresh(order)
    assert (order.payment_method == "changed") is expected_kept


def _escalate_new_field(client, db_session, cycle) -> Quarantine:
    inject_fault(client, "orders", FaultType.ADD_FIELD.value)
    assert cycle() == {**NOTHING, "escalated": 1}
    return db_session.execute(select(Quarantine).order_by(Quarantine.id.desc()).limit(1)).scalar_one()


def test_approved_field_is_accepted_in_later_batches_until_rolled_back(client, db_session, cycle, fetch):
    item = _escalate_new_field(client, db_session, cycle)
    approvals.approve(db_session, fetch, item.id)
    db_session.commit()
    assert cycle() == NOTHING

    approvals.rollback_schema_override(db_session, item.id)
    db_session.commit()
    assert cycle() == {**NOTHING, "escalated": 1}


def test_approved_field_does_not_hide_other_failures(client, db_session, cycle, fetch):
    item = _escalate_new_field(client, db_session, cycle)
    approvals.approve(db_session, fetch, item.id)
    db_session.commit()
    inject_fault(client, "orders", FaultType.ADD_FIELD.value, {"field": "coupon"})
    assert cycle() == {**NOTHING, "escalated": 1}


def test_one_rollback_deactivates_a_field_approved_twice(client, db_session, cycle, fetch):
    first = _escalate_new_field(client, db_session, cycle)
    second = _escalate_new_field(client, db_session, cycle)
    client.post("/admin/reset-faults")
    for item in (first, second):
        approvals.approve(db_session, fetch, item.id)
    approvals.rollback_schema_override(db_session, second.id)
    db_session.commit()

    inject_fault(client, "orders", FaultType.ADD_FIELD.value)
    assert cycle() == {**NOTHING, "escalated": 1}


def test_retry_accepts_an_approved_field(client, db_session, cycle, fetch):
    item = _escalate_new_field(client, db_session, cycle)
    approvals.approve(db_session, fetch, item.id)
    db_session.commit()
    accepted = repository.accepted_fields(db_session, EndpointName.ORDERS)
    assert retry_upstream_call(EndpointName.ORDERS, fetch, check="null_rate", accepted_fields=accepted) is None
