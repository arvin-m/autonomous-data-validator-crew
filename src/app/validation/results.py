from enum import Enum

from pydantic import BaseModel, Field


class FailureCategory(str, Enum):
    SCHEMA_DRIFT = "schema_drift"
    DATA_QUALITY = "data_quality"
    UPSTREAM_INSTABILITY = "upstream_instability"


class FieldFailure(BaseModel):
    field: str | None
    message: str
    category: FailureCategory


class RecordValidationResult(BaseModel):
    index: int
    natural_key: str | None
    passed: bool
    failures: list[FieldFailure] = Field(default_factory=list)


class BatchFinding(BaseModel):
    category: FailureCategory
    check: str
    field: str | None
    message: str
    affected_indices: list[int] = Field(default_factory=list)


class BatchValidationResult(BaseModel):
    entity_type: str
    passed: bool
    record_results: list[RecordValidationResult]
    batch_findings: list[BatchFinding] = Field(default_factory=list)


class ResponseValidationResult(BaseModel):
    category: FailureCategory
    check: str
    message: str
