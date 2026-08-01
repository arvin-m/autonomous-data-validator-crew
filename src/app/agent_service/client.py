import os
import time

import httpx

from app.mock_api.faults import EndpointName

DEFAULT_MOCK_API_BASE_URL = "http://mock-api:8000"
REQUEST_TIMEOUT_SECONDS = 10.0
# How slow an upstream response has to be before it counts as an instability incident. The
# detector and the retry verifier MUST share this: if the verifier is more permissive, a
# sustained slow upstream gets declared healthy on retry and reported as repaired when it isn't.
UPSTREAM_TIMEOUT_THRESHOLD_SECONDS = 1.0


def fetch_records(entity_type: EndpointName) -> tuple[int, float, bytes]:
    """Real HTTP call to the mock upstream API - agent-service and mock-api are separate
    containers, so this cannot reuse the in-process TestClient pattern the test suite uses."""
    base_url = os.environ.get("MOCK_API_BASE_URL", DEFAULT_MOCK_API_BASE_URL)
    start = time.monotonic()
    try:
        response = httpx.get(f"{base_url}/{entity_type.value}", timeout=REQUEST_TIMEOUT_SECONDS)
    except httpx.TimeoutException:
        return 504, time.monotonic() - start, b""
    return response.status_code, time.monotonic() - start, response.content
