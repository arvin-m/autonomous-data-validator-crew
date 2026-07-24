from datetime import datetime

from tests.helpers import inject_fault


def test_null_storm_fault_sets_target_field_null(client):
    inject_fault(client, "orders", "null_storm", {"field": "payment_method", "rate": 1.0})
    records = client.get("/orders").json()
    assert all(r["payment_method"] is None for r in records)


def test_duplicates_fault_grows_list_with_repeated_id(client):
    healthy = client.get("/orders").json()
    inject_fault(client, "orders", "duplicates", {"count": 3})
    corrupted = client.get("/orders").json()
    assert len(corrupted) == len(healthy) + 3
    ids = [r["order_id"] for r in corrupted]
    assert len(set(ids)) < len(ids)


def test_out_of_range_fault_produces_invalid_values(client):
    inject_fault(client, "inventory", "out_of_range", {"field": "quantity_available", "rate": 1.0})
    records = client.get("/inventory").json()
    assert all(r["quantity_available"] < 0 for r in records)


def test_malformed_date_fault_breaks_date_parsing(client):
    inject_fault(client, "customers", "malformed_date", {"field": "created_at", "rate": 1.0})
    records = client.get("/customers").json()
    for record in records:
        try:
            datetime.fromisoformat(record["created_at"])
        except ValueError:
            continue
        raise AssertionError("expected malformed date to fail parsing")
