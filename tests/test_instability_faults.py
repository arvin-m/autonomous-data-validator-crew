import json
import time

import pytest

from tests.helpers import inject_fault


def test_delay_fault_adds_latency(client):
    inject_fault(client, "orders", "delay", {"seconds": 0.3})
    start = time.perf_counter()
    client.get("/orders")
    elapsed = time.perf_counter() - start
    assert elapsed >= 0.3


def test_http_error_fault_returns_configured_status(client):
    inject_fault(client, "orders", "http_error", {"status_code": 503, "message": "boom"})
    response = client.get("/orders")
    assert response.status_code == 503
    assert response.json()["error"] == "boom"


def test_truncated_fault_produces_invalid_json(client):
    healthy_body = client.get("/orders").content
    inject_fault(client, "orders", "truncated", {"ratio": 0.5})
    response = client.get("/orders")
    assert len(response.content) < len(healthy_body)
    with pytest.raises(json.JSONDecodeError):
        json.loads(response.text)
