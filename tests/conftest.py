import pytest
from fastapi.testclient import TestClient

from app.mock_api.main import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def reset_faults_after_test(client):
    yield
    client.post("/admin/reset-faults")
