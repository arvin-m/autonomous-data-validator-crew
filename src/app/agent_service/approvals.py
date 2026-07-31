"""Human-decision orchestration: the approve/reject/rollback counterpart to runner.py's
automated cycle. Approving re-runs the exact fix the agent already proposed (stored on
Quarantine.proposed_fix) through the same executors graph/tools.py uses, so a human
decision is verified the same way an auto-applied one is - never a blind write.
"""

from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError, create_model
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.mock_api.faults import EndpointName
from app.storage import models, repository

from .graph.decisions import CoerceOrBackfillField, ProposeSchemaChange, RetryUpstreamCall
from .graph.tools import FetchFn, coerce_or_backfill_field, retry_upstream_call

_NATURAL_KEY_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "customer_id",
    EndpointName.INVENTORY: "sku",
    EndpointName.ORDERS: "order_id",
}


class QuarantineNotFoundError(Exception):
    pass


class AlreadyReviewedError(Exception):
    pass


class FixNotVerifiedError(Exception):
    pass


class NoActiveOverrideError(Exception):
    pass


def _get_quarantine(session: Session, quarantine_id: int) -> models.Quarantine:
    row = session.get(models.Quarantine, quarantine_id)
    if row is None:
        raise QuarantineNotFoundError(f"quarantine {quarantine_id} not found")
    return row


def list_by_status(session: Session, status: str | None = "pending") -> list[models.Quarantine]:
    stmt = select(models.Quarantine).order_by(models.Quarantine.id.desc())
    if status and status != "all":
        stmt = stmt.where(models.Quarantine.approval_status == status)
    return list(session.execute(stmt).scalars())


def serialize(row: models.Quarantine) -> dict[str, Any]:
    return {
        "id": row.id,
        "entity_type": row.entity_type,
        "reason": row.reason,
        "audit_log_id": row.audit_log_id,
        "approval_status": row.approval_status,
        "proposed_fix": row.proposed_fix,
        "record_count": row.record_count,
        "reviewer_note": row.reviewer_note,
        "quarantined_at": row.quarantined_at.isoformat() if row.quarantined_at else None,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
    }


def _group_records(row: models.Quarantine) -> list[dict[str, Any]]:
    """Every record this quarantine row covers. One upstream fault is one row, so approving it
    applies to the whole group - `raw_record` is just the representative one."""
    return [row.raw_record, *(row.additional_records or [])]


def _build_permissive_model(entity_type: EndpointName, field_name: str) -> type:
    base = repository.get_schema(entity_type)
    return create_model(f"{base.__name__}WithOverride", __base__=base, **{field_name: (Any | None, None)})


def _field_name(row: models.Quarantine) -> str | None:
    if not row.validation_errors:
        return None
    return row.validation_errors[0].get("field")


def _mark_reviewed(row: models.Quarantine, approval_status: str, reviewer_note: str | None) -> None:
    row.approval_status = approval_status
    row.reviewed_at = datetime.now(UTC)
    row.reviewer_note = reviewer_note


def _apply_schema_change(session: Session, row: models.Quarantine, confidence: float) -> None:
    entity_type = EndpointName(row.entity_type)
    field_name = _field_name(row)
    if not field_name:
        raise FixNotVerifiedError("no field name recorded for this schema-change proposal")

    permissive = _build_permissive_model(entity_type, field_name)
    # Verify every record in the group before writing any of them. Unlike the automated path,
    # an approval has no second place to put stragglers - the quarantine row it would fall back
    # to is the one being approved - so this is all-or-nothing rather than partial.
    validated_records = []
    for record in _group_records(row):
        try:
            permissive.model_validate(record)
        except ValidationError as exc:
            raise FixNotVerifiedError(f"record still fails validation with the override applied: {exc}") from None

        # The override widens what's *accepted*; the field's value still isn't persisted
        # anywhere (no column for it), so insert against the strict schema with it stripped.
        core_record = {k: v for k, v in record.items() if k != field_name}
        try:
            validated_records.append(repository.validate_record(entity_type, core_record))
        except ValidationError as exc:
            raise FixNotVerifiedError(f"record without the overridden field still fails validation: {exc}") from None

    for validated in validated_records:
        repository.insert_valid(session, entity_type, validated)
    audit = repository.write_audit_log(
        session,
        entity_type=entity_type,
        entity_id=row.raw_record.get(_NATURAL_KEY_FIELD[entity_type]),
        detected_issue=row.reason,
        proposed_action=f"schema_override:{field_name}",
        resolution="approved_applied",
        confidence_score=confidence,
    )
    session.add(
        models.SchemaOverride(
            entity_type=entity_type.value,
            field_name=field_name,
            is_active=True,
            applied_audit_log_id=audit.id,
        )
    )


def _apply_coerce_or_backfill(session: Session, row: models.Quarantine, args: dict, confidence: float) -> None:
    entity_type = EndpointName(row.entity_type)
    # All-or-nothing across the group, for the same reason as _apply_schema_change.
    validated_records = []
    for record in _group_records(row):
        repaired = coerce_or_backfill_field(
            record,
            field=args["field"],
            strategy=args["strategy"],
            coerce_to_type=args.get("coerce_to_type"),
            backfill_value=args.get("backfill_value"),
        )
        try:
            validated_records.append(repository.validate_record(entity_type, repaired))
        except ValidationError as exc:
            raise FixNotVerifiedError(f"fix did not pass re-validation: {exc}") from None

    for validated in validated_records:
        repository.insert_valid(session, entity_type, validated)
    # One audit row per human decision, matching the automated path.
    repository.write_audit_log(
        session,
        entity_type=entity_type,
        entity_id=getattr(validated_records[0], _NATURAL_KEY_FIELD[entity_type]),
        detected_issue=row.reason,
        proposed_action=f"coerce_or_backfill_field:{args['field']}",
        resolution="approved_applied",
        confidence_score=confidence,
    )


def _apply_retry_upstream(session: Session, row: models.Quarantine, fetch_fn: FetchFn, confidence: float) -> None:
    entity_type = EndpointName(row.entity_type)
    result = retry_upstream_call(entity_type, fetch_fn)
    if result is not None:
        raise FixNotVerifiedError(f"retry still failing: {result.message}")
    repository.write_audit_log(
        session,
        entity_type=entity_type,
        entity_id=None,
        detected_issue=row.reason,
        proposed_action="retry_upstream_call",
        resolution="approved_applied",
        confidence_score=confidence,
    )


def approve(
    session: Session, fetch_fn: FetchFn, quarantine_id: int, reviewer_note: str | None = None
) -> models.Quarantine:
    row = _get_quarantine(session, quarantine_id)
    if row.approval_status != "pending":
        raise AlreadyReviewedError(f"quarantine {quarantine_id} already {row.approval_status}")

    proposed_fix = row.proposed_fix or {}
    tool = proposed_fix.get("tool")
    args = proposed_fix.get("args") or {}
    confidence = float(args.get("confidence", 0.0))

    if tool == ProposeSchemaChange.__name__:
        _apply_schema_change(session, row, confidence)
    elif tool == CoerceOrBackfillField.__name__:
        _apply_coerce_or_backfill(session, row, args, confidence)
    elif tool == RetryUpstreamCall.__name__:
        _apply_retry_upstream(session, row, fetch_fn, confidence)
    else:
        repository.write_audit_log(
            session,
            entity_type=EndpointName(row.entity_type),
            entity_id=None,
            detected_issue=row.reason,
            proposed_action=tool or "none",
            resolution="approved_no_action",
            confidence_score=confidence,
        )

    _mark_reviewed(row, "approved", reviewer_note)
    session.flush()
    return row


def reject(session: Session, quarantine_id: int, reviewer_note: str | None = None) -> models.Quarantine:
    row = _get_quarantine(session, quarantine_id)
    if row.approval_status != "pending":
        raise AlreadyReviewedError(f"quarantine {quarantine_id} already {row.approval_status}")

    repository.write_audit_log(
        session,
        entity_type=EndpointName(row.entity_type),
        entity_id=None,
        detected_issue=row.reason,
        proposed_action=(row.proposed_fix or {}).get("tool") or "none",
        resolution="rejected",
        confidence_score=0.0,
    )
    _mark_reviewed(row, "rejected", reviewer_note)
    session.flush()
    return row


def rollback_schema_override(
    session: Session, quarantine_id: int, reviewer_note: str | None = None
) -> models.Quarantine:
    row = _get_quarantine(session, quarantine_id)
    tool = (row.proposed_fix or {}).get("tool")
    if tool != ProposeSchemaChange.__name__ or row.approval_status != "approved":
        raise NoActiveOverrideError(f"quarantine {quarantine_id} has no approved schema override to roll back")

    entity_type = EndpointName(row.entity_type)
    field_name = _field_name(row)
    stmt = select(models.SchemaOverride).where(
        models.SchemaOverride.entity_type == entity_type.value,
        models.SchemaOverride.field_name == field_name,
        models.SchemaOverride.is_active.is_(True),
    )
    override = session.execute(stmt).scalars().first()
    if override is None:
        raise NoActiveOverrideError(f"no active schema override for {entity_type.value}.{field_name}")

    audit = repository.write_audit_log(
        session,
        entity_type=entity_type,
        entity_id=None,
        detected_issue=row.reason,
        proposed_action=f"schema_override:{field_name}",
        resolution="rolled_back",
        confidence_score=0.0,
    )
    override.is_active = False
    override.rolled_back_at = datetime.now(UTC)
    override.rolled_back_audit_log_id = audit.id
    _mark_reviewed(row, row.approval_status, reviewer_note)
    session.flush()
    return row
