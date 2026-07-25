import time

import pytest

from app.mock_api.faults import DEFAULT_PARAMS, FAULT_CATEGORY, EndpointName, FaultType
from app.validation.results import BatchValidationResult, FailureCategory
from app.validation.service import validate, validate_response_health
from tests.helpers import inject_fault

_UPSTREAM_INSTABILITY_TIMEOUT_THRESHOLD = 1.0

_CATEGORY_BY_NAME = {
    "schema_drift": FailureCategory.SCHEMA_DRIFT,
    "data_quality": FailureCategory.DATA_QUALITY,
    "upstream_instability": FailureCategory.UPSTREAM_INSTABILITY,
}


def _category_present(result: BatchValidationResult, category: FailureCategory) -> bool:
    if any(f.category == category for r in result.record_results for f in r.failures):
        return True
    return any(f.category == category for f in result.batch_findings)


@pytest.mark.parametrize(
    "endpoint,fault_type",
    list(DEFAULT_PARAMS.keys()),
    ids=[f"{e.value}-{f.value}" for e, f in DEFAULT_PARAMS.keys()],
)
def test_every_fault_scenario_produces_correct_category(client, endpoint: EndpointName, fault_type: FaultType):
    expected_category = _CATEGORY_BY_NAME[FAULT_CATEGORY[fault_type]]

    inject_response = inject_fault(client, endpoint.value, fault_type.value)
    assert inject_response.status_code == 200

    start = time.perf_counter()
    response = client.get(f"/{endpoint.value}")
    elapsed = time.perf_counter() - start

    if expected_category == FailureCategory.UPSTREAM_INSTABILITY:
        health = validate_response_health(
            response.status_code,
            elapsed,
            response.content,
            timeout_threshold=_UPSTREAM_INSTABILITY_TIMEOUT_THRESHOLD,
        )
        assert health is not None, "expected an upstream_instability finding but got a healthy response"
        assert health.category == FailureCategory.UPSTREAM_INSTABILITY
        return

    assert response.status_code == 200
    records = response.json()
    result = validate(endpoint, records)
    assert _category_present(result, expected_category), (
        f"expected {expected_category} to be reported for {endpoint.value}/{fault_type.value}, "
        f"record_results={result.record_results}, batch_findings={result.batch_findings}"
    )


@pytest.mark.parametrize("endpoint", list(EndpointName))
def test_healthy_batch_produces_no_false_positives(client, endpoint: EndpointName):
    response = client.get(f"/{endpoint.value}")
    assert response.status_code == 200
    records = response.json()
    result = validate(endpoint, records)
    assert result.passed
    assert result.batch_findings == []
    assert all(r.passed for r in result.record_results)
