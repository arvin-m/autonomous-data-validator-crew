from typing import Any, Literal

from pydantic import BaseModel, Field

# These are choices, not side-effecting tools: bind_tools() lets the LLM pick one of
# these shapes and fill in its args, but nothing here executes anything. graph/tools.py
# holds the real executors, and there is deliberately no executor for ProposeSchemaChange -
# see graph/tools.py for why.


class RetryUpstreamCall(BaseModel):
    """Retry the upstream call. Appropriate when the failure looks transient (e.g. an
    upstream timeout, 5xx error, or truncated response) rather than a genuine data problem."""

    confidence: float = Field(ge=0.0, le=1.0, description="Confidence that a retry will resolve the issue")
    rationale: str = Field(description="Why a retry is the right move for this failure")


class CoerceOrBackfillField(BaseModel):
    """Coerce a field to its expected type or backfill it with a safe default value.
    Appropriate for data-quality issues on a single field (wrong type, null, out of range)
    where a well-understood fix exists."""

    field: str = Field(description="The field to coerce or backfill")
    strategy: Literal["coerce_type", "backfill_default"]
    coerce_to_type: str | None = Field(default=None, description="Target type, e.g. 'int', 'float', 'str'")
    backfill_value: Any = Field(default=None, description="Value to backfill if strategy is backfill_default")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence this fix is correct")
    rationale: str = Field(description="Why this fix is appropriate for this failure")


class QuarantineRecordDecision(BaseModel):
    """Give up on an automated fix and send the record to quarantine for manual review."""

    confidence: float = Field(ge=0.0, le=1.0, description="Confidence that quarantining (not fixing) is correct")
    rationale: str = Field(description="Why no automated fix is appropriate here")


class ProposeSchemaChange(BaseModel):
    """Propose a permanent schema change (e.g. accepting a renamed or newly added field).
    This is destructive and is never auto-executed - it always routes to human escalation,
    regardless of confidence."""

    proposed_change: str = Field(description="Plain-language description of the schema change")
    confidence: float = Field(ge=0.0, le=1.0, description="Confidence the proposed change is correct")
    rationale: str = Field(description="Why a schema change, not a data fix, is needed")


DECISION_SCHEMAS = [RetryUpstreamCall, CoerceOrBackfillField, QuarantineRecordDecision, ProposeSchemaChange]

DESTRUCTIVE_DECISIONS = {ProposeSchemaChange.__name__}

# Decisions that change nothing on their own and whose result is empirically verified before
# it can be reported as a repair. The confidence threshold exists to stop a doubtful *mutation*
# from landing; re-issuing an idempotent read mutates nothing, and retry_upstream_call re-checks
# the original failure against the freshly fetched data, so a retry chosen for the wrong reason
# fails verification and falls through to quarantine on its own. Gating it on confidence too is
# redundant, and actively harmful: a response-level incident carries no record, so quarantining
# one drops the whole batch and leaves a human a row with nothing in it to review.
#
# The exemption is only sound while that verification stays meaningful. Anything added here must
# re-check the incident it claims to have fixed, not merely observe that some unrelated signal
# now looks healthy.
THRESHOLD_EXEMPT_DECISIONS = {RetryUpstreamCall.__name__}
