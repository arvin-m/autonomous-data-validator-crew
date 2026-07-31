from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.mock_api import schemas
from app.mock_api.faults import EndpointName
from app.storage import models

_SCHEMA_BY_ENTITY: dict[EndpointName, type] = {
    EndpointName.CUSTOMERS: schemas.Customer,
    EndpointName.INVENTORY: schemas.InventoryItem,
    EndpointName.ORDERS: schemas.Order,
}
_NATURAL_KEY_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "customer_id",
    EndpointName.INVENTORY: "sku",
    EndpointName.ORDERS: "order_id",
}


def validate_record(entity_type: EndpointName, record: dict[str, Any]):
    """Re-validate a raw dict against its mock_api schema. Raises pydantic.ValidationError."""
    return _SCHEMA_BY_ENTITY[entity_type].model_validate(record)


def get_schema(entity_type: EndpointName) -> type:
    """The Pydantic model class for entity_type. Public so the approval flow can
    subclass it into a one-off permissive model for an approved schema override."""
    return _SCHEMA_BY_ENTITY[entity_type]


def ingest_record(session: Session, entity_type: EndpointName, record: dict[str, Any]):
    """Validate `record`; insert into the matching main table on success (with an
    auto_applied audit log entry), or quarantine it on ValidationError (with an
    escalated audit log entry). Flushes but never commits - caller commits."""
    try:
        validated = validate_record(entity_type, record)
    except ValidationError as exc:
        errors = exc.errors()
        reason = str(errors[0]["msg"]) if errors else "validation failed"
        return quarantine_record(session, entity_type, record, errors, reason=reason)

    row = insert_valid(session, entity_type, validated)
    write_audit_log(
        session,
        entity_type=entity_type,
        entity_id=getattr(validated, _NATURAL_KEY_FIELD[entity_type]),
        detected_issue="none",
        proposed_action="insert",
        resolution="auto_applied",
        confidence_score=1.0,
    )
    return row


def quarantine_record(
    session: Session,
    entity_type: EndpointName,
    record: dict[str, Any],
    validation_errors: list[dict[str, Any]],
    reason: str,
    confidence_score: float = 0.0,
    resolution: str = "escalated",
    proposed_fix: dict[str, Any] | None = None,
    trace_id: str | None = None,
    additional_records: list[dict[str, Any]] | None = None,
) -> models.Quarantine:
    """Insert a raw record and its validation errors into quarantine, plus an audit log
    entry (resolution defaults to "escalated"; the agent graph passes "quarantined"
    for its own low-confidence, non-destructive outcomes so the two are distinguishable).
    Public so the statistical validation layer can call it directly for failures
    Pydantic alone wouldn't catch. `proposed_fix` records the agent's proposed
    tool/args so a later human approval can reconstruct and re-run the exact fix.
    `trace_id` links this audit entry back to the LangSmith run that produced
    the incident, when one exists. `additional_records` holds the other records
    sharing this incident's failure, so one upstream fault yields one reviewable row."""
    audit = write_audit_log(
        session,
        entity_type=entity_type,
        entity_id=record.get(_NATURAL_KEY_FIELD[entity_type]),
        detected_issue=reason,
        proposed_action="quarantine",
        resolution=resolution,
        confidence_score=confidence_score,
        trace_id=trace_id,
    )
    quarantined = models.Quarantine(
        entity_type=entity_type.value,
        raw_record=record,
        validation_errors=validation_errors,
        reason=reason,
        audit_log_id=audit.id,
        proposed_fix=proposed_fix,
        additional_records=additional_records or None,
        record_count=1 + len(additional_records or []),
    )
    session.add(quarantined)
    session.flush()
    return quarantined


def write_audit_log(
    session: Session,
    *,
    entity_type: EndpointName,
    entity_id: str | None,
    detected_issue: str,
    proposed_action: str,
    resolution: str,
    confidence_score: float,
    trace_id: str | None = None,
) -> models.AuditLog:
    """Append-only insert. No update/delete counterpart exists in this module."""
    entry = models.AuditLog(
        entity_type=entity_type.value,
        entity_id=entity_id,
        detected_issue=detected_issue,
        proposed_action=proposed_action,
        resolution=resolution,
        confidence_score=confidence_score,
        trace_id=trace_id,
    )
    session.add(entry)
    session.flush()
    return entry


def get_audit_log(
    session: Session, *, entity_type: EndpointName | None = None, limit: int = 100
) -> list[models.AuditLog]:
    stmt = select(models.AuditLog).order_by(models.AuditLog.id.desc()).limit(limit)
    if entity_type is not None:
        stmt = stmt.where(models.AuditLog.entity_type == entity_type.value)
    return list(session.execute(stmt).scalars())


def list_quarantine(
    session: Session, *, entity_type: EndpointName | None = None, limit: int = 100
) -> list[models.Quarantine]:
    stmt = select(models.Quarantine).order_by(models.Quarantine.id.desc()).limit(limit)
    if entity_type is not None:
        stmt = stmt.where(models.Quarantine.entity_type == entity_type.value)
    return list(session.execute(stmt).scalars())


def insert_valid(session: Session, entity_type: EndpointName, validated):
    """Insert an already-validated Pydantic model into its matching table. Public so
    the agent graph can insert a repaired record without re-triggering
    ingest_record's own auto_applied audit log entry (the graph writes its own, richer
    entry reflecting the repair's actual confidence)."""
    if entity_type is EndpointName.CUSTOMERS:
        row = models.Customer(
            **validated.model_dump(exclude={"loyalty_tier"}),
            loyalty_tier=validated.loyalty_tier.value,
        )
    elif entity_type is EndpointName.INVENTORY:
        row = models.Inventory(**validated.model_dump())
    else:
        row = models.Order(
            **validated.model_dump(exclude={"line_items", "status"}),
            status=validated.status.value,
            line_items=[
                models.OrderLineItem(sku=li.sku, quantity=li.quantity, unit_price=li.unit_price)
                for li in validated.line_items
            ],
        )
    session.add(row)
    session.flush()
    return row
