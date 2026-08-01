"""Real, side-effecting executors - one per non-destructive decision in decisions.py.

There is deliberately no executor here for ProposeSchemaChange. That absence is the
structural guarantee behind "destructive proposals never auto-execute": even if the
graph's routing logic had a bug, there is no function anywhere in this codebase that
would apply a schema change, so it is not merely gated by a confidence threshold.
"""

from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.agent_service.client import UPSTREAM_TIMEOUT_THRESHOLD_SECONDS
from app.mock_api.faults import EndpointName
from app.storage import models, repository
from app.validation.results import ResponseValidationResult
from app.validation.service import validate_response_health

FetchFn = Callable[[EndpointName], tuple[int, float, bytes]]


def retry_upstream_call(entity_type: EndpointName, fetch_fn: FetchFn) -> ResponseValidationResult | None:
    """Re-fetch the entity from the upstream mock API and re-run the response-health check.
    Returns None if the retry came back healthy, or the (possibly still-failing) result."""
    status_code, elapsed_seconds, raw_body = fetch_fn(entity_type)
    return validate_response_health(
        status_code, elapsed_seconds, raw_body, timeout_threshold=UPSTREAM_TIMEOUT_THRESHOLD_SECONDS
    )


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
