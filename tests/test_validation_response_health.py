from app.validation.results import FailureCategory
from app.validation.service import validate_response_health


def test_healthy_response_returns_none():
    result = validate_response_health(200, elapsed_seconds=0.1, raw_body=b"[]")
    assert result is None


def test_http_error_status_flagged():
    result = validate_response_health(503, elapsed_seconds=0.1, raw_body=b'{"error": "boom"}')
    assert result is not None
    assert result.category == FailureCategory.UPSTREAM_INSTABILITY
    assert result.check == "http_error"


def test_elapsed_time_over_threshold_flagged():
    result = validate_response_health(200, elapsed_seconds=6.0, raw_body=b"[]", timeout_threshold=5.0)
    assert result is not None
    assert result.category == FailureCategory.UPSTREAM_INSTABILITY
    assert result.check == "delay"


def test_truncated_invalid_json_flagged():
    result = validate_response_health(200, elapsed_seconds=0.1, raw_body=b'[{"order_id": "ORD-0000')
    assert result is not None
    assert result.category == FailureCategory.UPSTREAM_INSTABILITY
    assert result.check == "truncated"
