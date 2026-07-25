from typing import Any

from pydantic import ValidationError

from app.mock_api import schemas
from app.mock_api.faults import EndpointName
from app.validation.results import FailureCategory, FieldFailure, RecordValidationResult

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


def _categorize(err: dict[str, Any], record: dict[str, Any]) -> FailureCategory:
    err_type = err["type"]
    loc = err["loc"]
    field = loc[0] if loc else None

    if err_type in ("extra_forbidden", "missing"):
        return FailureCategory.SCHEMA_DRIFT
    if "date" in err_type or "datetime" in err_type:
        return FailureCategory.DATA_QUALITY
    if field is not None and record.get(field) is None:
        return FailureCategory.DATA_QUALITY
    return FailureCategory.SCHEMA_DRIFT


def validate_structural(
    entity_type: EndpointName, index: int, record: dict[str, Any]
) -> RecordValidationResult:
    """Re-validate a raw record against its mock_api schema. A Pydantic ValidationError
    is not always schema_drift in this project's taxonomy - null_storm and malformed_date
    also fail Pydantic, but must be categorized as data_quality to match FAULT_CATEGORY."""
    schema = _SCHEMA_BY_ENTITY[entity_type]
    natural_key = record.get(_NATURAL_KEY_FIELD[entity_type])
    try:
        schema.model_validate(record)
        return RecordValidationResult(index=index, natural_key=natural_key, passed=True)
    except ValidationError as exc:
        failures = [
            FieldFailure(
                field=".".join(str(p) for p in err["loc"]) or None,
                message=err["msg"],
                category=_categorize(err, record),
            )
            for err in exc.errors()
        ]
        return RecordValidationResult(
            index=index, natural_key=natural_key, passed=False, failures=failures
        )
