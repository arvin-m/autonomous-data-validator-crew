from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.mock_api.faults import EndpointName
from app.storage.db import session_scope

from . import approvals
from .client import fetch_records
from .runner import run_cycle

app = FastAPI(title="agent-service")


class ReviewRequest(BaseModel):
    reviewer_note: str | None = None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/run-cycle")
def run_cycle_endpoint(entity_type: EndpointName | None = None) -> dict[str, dict[str, int]]:
    """Fetch from the mock upstream API, validate, and run the agent graph over every
    incident found. Omit entity_type to run all three endpoints in one call."""
    entity_types = [entity_type] if entity_type is not None else list(EndpointName)
    return {et.value: run_cycle(et) for et in entity_types}


@app.get("/approvals")
def list_approvals(status: str = "pending") -> list[dict[str, Any]]:
    """The pending-approval queue: quarantined and escalated records awaiting a human
    decision, backed by the same quarantine/audit tables the rest of the pipeline uses."""
    with session_scope() as session:
        rows = approvals.list_by_status(session, status)
        return [approvals.serialize(row) for row in rows]


@app.post("/approvals/{quarantine_id}/approve")
def approve_approval(quarantine_id: int, body: ReviewRequest = ReviewRequest()) -> dict[str, Any]:
    try:
        with session_scope() as session:
            row = approvals.approve(session, fetch_records, quarantine_id, body.reviewer_note)
            return approvals.serialize(row)
    except approvals.QuarantineNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except approvals.AlreadyReviewedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except approvals.FixNotVerifiedError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/approvals/{quarantine_id}/reject")
def reject_approval(quarantine_id: int, body: ReviewRequest = ReviewRequest()) -> dict[str, Any]:
    try:
        with session_scope() as session:
            row = approvals.reject(session, quarantine_id, body.reviewer_note)
            return approvals.serialize(row)
    except approvals.QuarantineNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except approvals.AlreadyReviewedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/approvals/{quarantine_id}/rollback")
def rollback_approval(quarantine_id: int, body: ReviewRequest = ReviewRequest()) -> dict[str, Any]:
    try:
        with session_scope() as session:
            row = approvals.rollback_schema_override(session, quarantine_id, body.reviewer_note)
            return approvals.serialize(row)
    except approvals.QuarantineNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except approvals.NoActiveOverrideError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
