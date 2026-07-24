from app.mock_api.schemas import InventoryItem


def test_get_inventory_healthy_shape(client):
    response = client.get("/inventory")
    assert response.status_code == 200
    records = response.json()
    assert len(records) > 0
    for record in records:
        InventoryItem.model_validate(record)
