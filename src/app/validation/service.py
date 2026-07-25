import json
from typing import Any

from app.mock_api.faults import EndpointName
from app.validation.results import BatchValidationResult, FailureCategory, ResponseValidationResult
from app.validation.statistical import run_statistical_checks
from app.validation.structural import validate_structural


def validate(entity_type: EndpointName, records: list[dict[str, Any]]) -> BatchValidationResult:
    """Pure, deterministic entry point: no LLM or network call. Runs Pydantic structural
    checks per record plus Great Expectations statistical checks across the batch."""
    record_results = [
        validate_structural(entity_type, index, record) for index, record in enumerate(records)
    ]
    batch_findings = run_statistical_checks(entity_type, records)
    passed = all(r.passed for r in record_results) and not batch_findings
    return BatchValidationResult(
        entity_type=entity_type.value,
        passed=passed,
        record_results=record_results,
        batch_findings=batch_findings,
    )


def validate_response_health(
    status_code: int,
    elapsed_seconds: float,
    raw_body: bytes | str,
    timeout_threshold: float = 5.0,
) -> ResponseValidationResult | None:
    """Covers the 3 upstream_instability faults, which corrupt the HTTP response itself
    (error status, latency, truncated body) rather than any record's content, so there is
    nothing for `validate()` to parse yet. Call this first; only call `validate()` if this
    returns None (a healthy response)."""
    if status_code >= 400:
        return ResponseValidationResult(
            category=FailureCategory.UPSTREAM_INSTABILITY,
            check="http_error",
            message=f"upstream returned status {status_code}",
        )
    if elapsed_seconds > timeout_threshold:
        return ResponseValidationResult(
            category=FailureCategory.UPSTREAM_INSTABILITY,
            check="delay",
            message=f"response took {elapsed_seconds:.2f}s, exceeding {timeout_threshold}s threshold",
        )
    try:
        json.loads(raw_body)
    except (json.JSONDecodeError, TypeError):
        return ResponseValidationResult(
            category=FailureCategory.UPSTREAM_INSTABILITY,
            check="truncated",
            message="response body is not valid JSON",
        )
    return None
