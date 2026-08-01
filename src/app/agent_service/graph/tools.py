"""Real, side-effecting executors - one per non-destructive decision in decisions.py.

There is deliberately no executor here for ProposeSchemaChange. That absence is the
structural guarantee behind "destructive proposals never auto-execute": even if the
graph's routing logic had a bug, there is no function anywhere in this codebase that
would apply a schema change, so it is not merely gated by a confidence threshold.
"""

import json
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.agent_service.client import UPSTREAM_TIMEOUT_THRESHOLD_SECONDS
from app.mock_api.faults import EndpointName
from app.storage import models, repository
from app.validation.results import BatchValidationResult
from app.validation.service import validate, validate_response_health

FetchFn = Callable[[EndpointName], tuple[int, float, bytes]]

# Incidents raised by validate_response_health, i.e. the ones a clean response genuinely fixes.
RESPONSE_LEVEL_CHECKS = frozenset({"http_error", "delay", "truncated"})


def retry_upstream_call(
    entity_type: EndpointName,
    fetch_fn: FetchFn,
    *,
    check: str | None = None,
    field: str | None = None,
) -> str | None:
    """Re-fetch the entity and decide whether the incident that prompted the retry is gone.
    Returns None when it is resolved, otherwise a human-readable reason why it is not.

    A healthy HTTP response is NOT sufficient evidence of a repair. Only the three
    response-level faults (`http_error`, `delay`, `truncated`) are actually fixed by the
    response coming back clean. For a record- or batch-level failure, the upstream will happily
    return 200 with exactly the same bad data, so verifying response health alone reports a
    repair that never happened and silently drops the batch. So the original failure is
    re-checked against the freshly fetched records, and the retry only counts if it is gone.
    """
    status_code, elapsed_seconds, raw_body = fetch_fn(entity_type)
    health = validate_response_health(
        status_code, elapsed_seconds, raw_body, timeout_threshold=UPSTREAM_TIMEOUT_THRESHOLD_SECONDS
    )
    if health is not None:
        return health.message
    if check in RESPONSE_LEVEL_CHECKS:
        return None

    try:
        records = json.loads(raw_body)
    except (json.JSONDecodeError, TypeError) as exc:
        return f"retry returned a body that could not be parsed: {exc}"

    result = validate(entity_type, records)
    if result.passed:
        return None
    return f"retry returned data that still fails validation: {_describe_failure(result, check, field)}"


def _describe_failure(result: BatchValidationResult, check: str | None, field: str | None) -> str:
    """Prefer the failure matching the original incident, so the audit trail says the retry did
    not fix *this* problem rather than merely that something is still wrong."""
    for finding in result.batch_findings:
        if (check is None or finding.check == check) and (field is None or finding.field == field):
            return finding.message
    for record_result in result.record_results:
        for failure in record_result.failures:
            if field is None or failure.field == field:
                return failure.message
    failed = sum(1 for r in result.record_results if not r.passed)
    return f"{failed} record(s) still failing validation"


def coerce_or_backfill_field(
    record: dict[str, Any],
    field: str,
    strategy: str,
    coerce_to_type: str | None = None,
    backfill_value: Any = None,
) -> dict[str, Any]:
    """Pure transform: returns a new record dict with `field` fixed, does not touch storage."""
    repaired = dict(record)
    if strategy == "backfill_default":
        repaired[field] = backfill_value
        return repaired

    value = repaired.get(field)
    try:
        if coerce_to_type == "int":
            repaired[field] = int(value)
        elif coerce_to_type == "float":
            repaired[field] = float(value)
        elif coerce_to_type == "str":
            repaired[field] = str(value)
        elif coerce_to_type == "bool":
            repaired[field] = bool(value)
    except (TypeError, ValueError):
        pass
    return repaired


def quarantine_record_tool(
    session: Session,
    entity_type: EndpointName,
    record: dict[str, Any],
    validation_errors: list[dict[str, Any]],
    reason: str,
    confidence_score: float,
    resolution: str,
    proposed_fix: dict[str, Any] | None = None,
    trace_id: str | None = None,
    additional_records: list[dict[str, Any]] | None = None,
) -> models.Quarantine:
    """Thin wrapper around storage.repository.quarantine_record for the graph's
    quarantine/escalate terminal nodes."""
    return repository.quarantine_record(
        session,
        entity_type,
        record,
        validation_errors,
        reason=reason,
        confidence_score=confidence_score,
        resolution=resolution,
        proposed_fix=proposed_fix,
        trace_id=trace_id,
        additional_records=additional_records,
    )
