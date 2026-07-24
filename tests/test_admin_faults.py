from tests.helpers import inject_fault


def test_get_faults_reflects_injected_fault(client):
    inject_fault(client, "orders", "drop_field", {"field": "shipping_address"})
    faults = client.get("/admin/faults").json()
    assert len(faults["orders"]) == 1
    assert faults["orders"][0]["fault_type"] == "drop_field"
    assert faults["inventory"] == []
    assert faults["customers"] == []


def test_reset_faults_restores_healthy_response(client):
    inject_fault(client, "orders", "drop_field", {"field": "shipping_address"})
    corrupted = client.get("/orders").json()
    assert all("shipping_address" not in r for r in corrupted)

    reset_response = client.post("/admin/reset-faults", json={"endpoint": "orders"})
    assert reset_response.json()["cleared_count"] == 1

    healthy = client.get("/orders").json()
    assert all("shipping_address" in r for r in healthy)
