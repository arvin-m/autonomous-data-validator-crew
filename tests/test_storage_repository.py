from app.mock_api.faults import EndpointName
from app.mock_api.generator import generate_customers, generate_inventory, generate_orders
from app.storage import repository
from app.storage.models import Customer, Order, OrderLineItem, Quarantine


def _valid_customer_record() -> dict:
    return generate_customers(1)[0].model_dump(mode="json")


def _valid_order_record() -> dict:
    customers = generate_customers(1)
    inventory = generate_inventory(1)
    return generate_orders(1, customers, inventory)[0].model_dump(mode="json")


def test_ingest_record_valid_customer_inserts_into_main_table(db_session):
    record = _valid_customer_record()

    repository.ingest_record(db_session, EndpointName.CUSTOMERS, record)
    db_session.commit()

    assert db_session.get(Customer, record["customer_id"]) is not None
    assert db_session.query(Quarantine).count() == 0

    [entry] = repository.get_audit_log(db_session, entity_type=EndpointName.CUSTOMERS)
    assert entry.resolution == "auto_applied"


def test_ingest_record_invalid_customer_routes_to_quarantine(db_session):
    record = _valid_customer_record()
    record["loyalty_points"] = "not-a-number"

    repository.ingest_record(db_session, EndpointName.CUSTOMERS, record)
    db_session.commit()

    assert db_session.get(Customer, record["customer_id"]) is None
    [quarantined] = repository.list_quarantine(db_session, entity_type=EndpointName.CUSTOMERS)
    assert quarantined.entity_type == "customers"
    assert quarantined.raw_record["customer_id"] == record["customer_id"]
    assert quarantined.validation_errors

    [entry] = repository.get_audit_log(db_session, entity_type=EndpointName.CUSTOMERS)
    assert entry.resolution == "escalated"


def test_ingest_record_invalid_order_does_not_leak_partial_line_items(db_session):
    record = _valid_order_record()
    record["total_amount"] = "not-a-number"

    repository.ingest_record(db_session, EndpointName.ORDERS, record)
    db_session.commit()

    assert db_session.get(Order, record["order_id"]) is None
    assert db_session.query(OrderLineItem).count() == 0
    assert db_session.query(Quarantine).count() == 1


def test_write_and_get_audit_log_filters_by_entity_type(db_session):
    repository.write_audit_log(
        db_session,
        entity_type=EndpointName.CUSTOMERS,
        entity_id="CUST-00001",
        detected_issue="none",
        proposed_action="insert",
        resolution="auto_applied",
        confidence_score=1.0,
    )
    repository.write_audit_log(
        db_session,
        entity_type=EndpointName.ORDERS,
        entity_id="ORD-000001",
        detected_issue="none",
        proposed_action="insert",
        resolution="auto_applied",
        confidence_score=1.0,
    )
    db_session.commit()

    customer_entries = repository.get_audit_log(db_session, entity_type=EndpointName.CUSTOMERS)
    assert len(customer_entries) == 1
    assert customer_entries[0].entity_type == "customers"


def test_list_quarantine_filters_by_entity_type(db_session):
    repository.quarantine_record(
        db_session,
        EndpointName.CUSTOMERS,
        {"customer_id": "CUST-00001"},
        [{"msg": "broken"}],
        reason="broken",
    )
    repository.quarantine_record(
        db_session,
        EndpointName.INVENTORY,
        {"sku": "SKU-00001"},
        [{"msg": "broken"}],
        reason="broken",
    )
    db_session.commit()

    customer_quarantine = repository.list_quarantine(db_session, entity_type=EndpointName.CUSTOMERS)
    assert len(customer_quarantine) == 1
    assert customer_quarantine[0].entity_type == "customers"


def test_repository_exposes_no_update_or_delete_for_audit_log_or_quarantine():
    for name in dir(repository):
        lowered = name.lower()
        assert "update" not in lowered
        assert "delete" not in lowered
