import pytest
from pydantic import ValidationError

from app.mock_api.schemas import Order
from tests.helpers import inject_fault


def test_add_field_fault_breaks_schema(client):
    inject_fault(client, "orders", "add_field")
    records = client.get("/orders").json()
    assert all("discount_code" in r for r in records)
    with pytest.raises(ValidationError):
        Order.model_validate(records[0])


def test_rename_field_fault_breaks_schema(client):
    inject_fault(client, "orders", "rename_field")
    records = client.get("/orders").json()
    assert all("total_amount" not in r and "total_usd" in r for r in records)
    with pytest.raises(ValidationError):
        Order.model_validate(records[0])


def test_drop_field_fault_breaks_schema(client):
    inject_fault(client, "orders", "drop_field")
    records = client.get("/orders").json()
    assert all("shipping_address" not in r for r in records)
    with pytest.raises(ValidationError):
        Order.model_validate(records[0])


def test_type_change_fault_breaks_schema(client):
    inject_fault(client, "orders", "type_change")
    records = client.get("/orders").json()
    assert all(isinstance(r["total_amount"], str) for r in records)
    with pytest.raises(ValidationError):
        Order.model_validate(records[0])
