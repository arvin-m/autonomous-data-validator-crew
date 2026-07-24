from app.mock_api.schemas import Order


def test_get_orders_healthy_shape(client):
    response = client.get("/orders")
    assert response.status_code == 200
    records = response.json()
    assert len(records) > 0
    for record in records:
        Order.model_validate(record)


def test_orders_reference_valid_customers_and_skus(client):
    orders = client.get("/orders").json()
    customer_ids = {c["customer_id"] for c in client.get("/customers").json()}
    skus = {i["sku"] for i in client.get("/inventory").json()}

    for order in orders:
        assert order["customer_id"] in customer_ids
        for line_item in order["line_items"]:
            assert line_item["sku"] in skus
