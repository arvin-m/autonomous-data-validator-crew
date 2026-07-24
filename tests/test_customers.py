from app.mock_api.schemas import Customer


def test_get_customers_healthy_shape(client):
    response = client.get("/customers")
    assert response.status_code == 200
    records = response.json()
    assert len(records) > 0
    for record in records:
        Customer.model_validate(record)
