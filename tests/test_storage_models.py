from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.storage.models import AuditLog, Customer, Order, OrderLineItem


def test_create_all_creates_expected_tables(db_engine):
    from sqlalchemy import inspect

    tables = set(inspect(db_engine).get_table_names())
    assert {"customers", "inventory", "orders", "order_line_items", "audit_log", "quarantine"} <= tables


def test_customer_round_trip(db_session):
    customer = Customer(
        customer_id="CUST-00001",
        first_name="Ada",
        last_name="Lovelace",
        email="ada@example.com",
        phone="555-0100",
        address="1 Analytical Engine Way",
        city="London",
        state="LDN",
        zip_code="00000",
        country="UK",
        loyalty_tier="gold",
        loyalty_points=100,
        created_at=datetime(2024, 1, 1),
    )
    db_session.add(customer)
    db_session.commit()

    fetched = db_session.get(Customer, "CUST-00001")
    assert fetched is not None
    assert fetched.email == "ada@example.com"


def test_order_line_items_cascade_delete(db_session):
    order = Order(
        order_id="ORD-000001",
        customer_id="CUST-00001",
        status="pending",
        order_date=datetime(2024, 1, 1),
        shipping_address="1 Analytical Engine Way",
        total_amount=42.50,
        payment_method="card",
        line_items=[
            OrderLineItem(sku="SKU-00001", quantity=1, unit_price=20.0),
            OrderLineItem(sku="SKU-00002", quantity=2, unit_price=11.25),
        ],
    )
    db_session.add(order)
    db_session.commit()

    assert db_session.execute(select(OrderLineItem)).scalars().all()

    db_session.delete(order)
    db_session.commit()

    assert db_session.execute(select(OrderLineItem)).scalars().all() == []


def test_audit_log_confidence_check_constraint_rejects_out_of_range(db_session):
    entry = AuditLog(
        entity_type="orders",
        entity_id="ORD-000001",
        detected_issue="none",
        proposed_action="insert",
        resolution="auto_applied",
        confidence_score=1.5,
    )
    db_session.add(entry)
    with pytest.raises(IntegrityError):
        db_session.commit()
