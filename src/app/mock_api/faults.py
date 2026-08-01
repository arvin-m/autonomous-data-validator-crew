import asyncio
import copy
import json
import random
from enum import Enum
from typing import Any

from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field


class EndpointName(str, Enum):
    ORDERS = "orders"
    INVENTORY = "inventory"
    CUSTOMERS = "customers"


class FaultType(str, Enum):
    ADD_FIELD = "add_field"
    RENAME_FIELD = "rename_field"
    DROP_FIELD = "drop_field"
    TYPE_CHANGE = "type_change"
    NULL_STORM = "null_storm"
    DUPLICATES = "duplicates"
    OUT_OF_RANGE = "out_of_range"
    MALFORMED_DATE = "malformed_date"
    DELAY = "delay"
    HTTP_ERROR = "http_error"
    TRUNCATED = "truncated"


FAULT_CATEGORY: dict[FaultType, str] = {
    FaultType.ADD_FIELD: "schema_drift",
    FaultType.RENAME_FIELD: "schema_drift",
    FaultType.DROP_FIELD: "schema_drift",
    FaultType.TYPE_CHANGE: "schema_drift",
    FaultType.NULL_STORM: "data_quality",
    FaultType.DUPLICATES: "data_quality",
    FaultType.OUT_OF_RANGE: "data_quality",
    FaultType.MALFORMED_DATE: "data_quality",
    FaultType.DELAY: "upstream_instability",
    FaultType.HTTP_ERROR: "upstream_instability",
    FaultType.TRUNCATED: "upstream_instability",
}

# Sensible per-endpoint defaults so `params: {}` works out of the box.
DEFAULT_PARAMS: dict[tuple[EndpointName, FaultType], dict[str, Any]] = {
    (EndpointName.ORDERS, FaultType.ADD_FIELD): {"field": "discount_code", "value": "PROMO-SPRING"},
    (EndpointName.INVENTORY, FaultType.ADD_FIELD): {"field": "discount_code", "value": "PROMO-SPRING"},
    (EndpointName.CUSTOMERS, FaultType.ADD_FIELD): {"field": "discount_code", "value": "PROMO-SPRING"},
    (EndpointName.ORDERS, FaultType.RENAME_FIELD): {"field": "total_amount", "new_field": "total_usd"},
    (EndpointName.INVENTORY, FaultType.RENAME_FIELD): {"field": "unit_price", "new_field": "price_usd"},
    (EndpointName.CUSTOMERS, FaultType.RENAME_FIELD): {"field": "email", "new_field": "email_address"},
    (EndpointName.ORDERS, FaultType.DROP_FIELD): {"field": "shipping_address"},
    (EndpointName.INVENTORY, FaultType.DROP_FIELD): {"field": "warehouse_location"},
    (EndpointName.CUSTOMERS, FaultType.DROP_FIELD): {"field": "phone"},
    (EndpointName.ORDERS, FaultType.TYPE_CHANGE): {"field": "total_amount", "to_type": "str"},
    (EndpointName.INVENTORY, FaultType.TYPE_CHANGE): {"field": "unit_price", "to_type": "str"},
    (EndpointName.CUSTOMERS, FaultType.TYPE_CHANGE): {"field": "loyalty_points", "to_type": "str"},
    (EndpointName.ORDERS, FaultType.NULL_STORM): {"field": "payment_method", "rate": 0.3},
    (EndpointName.INVENTORY, FaultType.NULL_STORM): {"field": "reorder_threshold", "rate": 0.3},
    (EndpointName.CUSTOMERS, FaultType.NULL_STORM): {"field": "email", "rate": 0.3},
    (EndpointName.ORDERS, FaultType.DUPLICATES): {"count": 3},
    (EndpointName.INVENTORY, FaultType.DUPLICATES): {"count": 3},
    (EndpointName.CUSTOMERS, FaultType.DUPLICATES): {"count": 3},
    (EndpointName.ORDERS, FaultType.OUT_OF_RANGE): {"field": "total_amount", "rate": 0.3},
    (EndpointName.INVENTORY, FaultType.OUT_OF_RANGE): {"field": "quantity_available", "rate": 0.3},
    (EndpointName.CUSTOMERS, FaultType.OUT_OF_RANGE): {"field": "loyalty_points", "rate": 0.3},
    (EndpointName.ORDERS, FaultType.MALFORMED_DATE): {"field": "order_date", "rate": 0.3, "style": "invalid_string"},
    (EndpointName.INVENTORY, FaultType.MALFORMED_DATE): {
        "field": "last_restocked_at",
        "rate": 0.3,
        "style": "invalid_string",
    },
    (EndpointName.CUSTOMERS, FaultType.MALFORMED_DATE): {"field": "created_at", "rate": 0.3, "style": "invalid_string"},
    (EndpointName.ORDERS, FaultType.DELAY): {"seconds": 2.0},
    (EndpointName.INVENTORY, FaultType.DELAY): {"seconds": 2.0},
    (EndpointName.CUSTOMERS, FaultType.DELAY): {"seconds": 2.0},
    (EndpointName.ORDERS, FaultType.HTTP_ERROR): {"status_code": 503, "message": "Upstream service unavailable"},
    (EndpointName.INVENTORY, FaultType.HTTP_ERROR): {"status_code": 503, "message": "Upstream service unavailable"},
    (EndpointName.CUSTOMERS, FaultType.HTTP_ERROR): {"status_code": 503, "message": "Upstream service unavailable"},
    (EndpointName.ORDERS, FaultType.TRUNCATED): {"ratio": 0.6},
    (EndpointName.INVENTORY, FaultType.TRUNCATED): {"ratio": 0.6},
    (EndpointName.CUSTOMERS, FaultType.TRUNCATED): {"ratio": 0.6},
}


class FaultConfig(BaseModel):
    id: str
    endpoint: EndpointName
    fault_type: FaultType
    params: dict[str, Any] = Field(default_factory=dict)
    # Responses this fault still applies to. None means it persists until reset. Setting it to 1
    # models a *transient* failure - the blip a self-healing pipeline is supposed to ride out on
    # its own, as opposed to a sustained outage that genuinely needs a human.
    expires_after: int | None = None


class FaultInjectionRequest(BaseModel):
    endpoint: EndpointName
    fault_type: FaultType
    params: dict[str, Any] = Field(default_factory=dict)
    expires_after: int | None = None


class ResetFaultsRequest(BaseModel):
    endpoint: EndpointName | None = None


class FaultRegistry:
    def __init__(self) -> None:
        self._faults: dict[EndpointName, list[FaultConfig]] = {e: [] for e in EndpointName}
        self._next_id = 1

    def add(
        self,
        endpoint: EndpointName,
        fault_type: FaultType,
        params: dict[str, Any],
        expires_after: int | None = None,
    ) -> FaultConfig:
        merged_params = {**DEFAULT_PARAMS.get((endpoint, fault_type), {}), **params}
        config = FaultConfig(
            id=f"fault-{self._next_id}",
            endpoint=endpoint,
            fault_type=fault_type,
            params=merged_params,
            expires_after=expires_after,
        )
        self._next_id += 1
        self._faults[endpoint].append(config)
        return config

    def reset(self, endpoint: EndpointName | None = None) -> int:
        if endpoint is None:
            cleared = sum(len(faults) for faults in self._faults.values())
            for e in self._faults:
                self._faults[e] = []
            return cleared
        cleared = len(self._faults[endpoint])
        self._faults[endpoint] = []
        return cleared

    def active(self) -> dict[EndpointName, list[FaultConfig]]:
        return self._faults

    def for_endpoint(self, endpoint: EndpointName) -> list[FaultConfig]:
        return self._faults[endpoint]

    def consume(self, endpoint: EndpointName) -> None:
        """Age expiring faults by one response. Called after a response is built, so the fault
        applies to the response that consumed it."""
        surviving = []
        for fault in self._faults[endpoint]:
            if fault.expires_after is None:
                surviving.append(fault)
                continue
            fault.expires_after -= 1
            if fault.expires_after > 0:
                surviving.append(fault)
        self._faults[endpoint] = surviving


registry = FaultRegistry()


def _coerce(value: Any, to_type: str) -> Any:
    try:
        if to_type == "str":
            return str(value)
        if to_type == "int":
            return int(value)
        if to_type == "float":
            return float(value)
        if to_type == "bool":
            return bool(value)
        if to_type == "null":
            return None
    except (TypeError, ValueError):
        return value
    return value


def _apply_add_field(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    value = params.get("value", "INJECTED")
    for record in records:
        record[field] = value
    return records


def _apply_rename_field(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    new_field = params["new_field"]
    for record in records:
        if field in record:
            record[new_field] = record.pop(field)
    return records


def _apply_drop_field(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    for record in records:
        record.pop(field, None)
    return records


def _apply_type_change(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    to_type = params.get("to_type", "str")
    for record in records:
        if field in record:
            record[field] = _coerce(record[field], to_type)
    return records


def _apply_null_storm(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    rate = params.get("rate", 0.3)
    for record in records:
        if random.random() < rate:
            record[field] = None
    return records


def _apply_duplicates(records: list[dict], params: dict) -> list[dict]:
    count = params.get("count", 3)
    if records:
        picks = random.choices(records, k=count)
        records.extend(copy.deepcopy(pick) for pick in picks)
    return records


def _apply_out_of_range(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    rate = params.get("rate", 0.3)
    for record in records:
        if field in record and isinstance(record[field], (int, float)) and random.random() < rate:
            record[field] = -abs(record[field]) - 1000
    return records


def _apply_malformed_date(records: list[dict], params: dict) -> list[dict]:
    field = params["field"]
    rate = params.get("rate", 0.3)
    style = params.get("style", "invalid_string")
    for record in records:
        if field in record and random.random() < rate:
            if style == "wrong_format":
                record[field] = "07/23/2026"
            elif style == "epoch_int":
                record[field] = 1234567890
            else:
                record[field] = "not-a-date"
    return records


ROW_LEVEL_APPLIERS = {
    FaultType.ADD_FIELD: _apply_add_field,
    FaultType.RENAME_FIELD: _apply_rename_field,
    FaultType.DROP_FIELD: _apply_drop_field,
    FaultType.TYPE_CHANGE: _apply_type_change,
    FaultType.NULL_STORM: _apply_null_storm,
    FaultType.DUPLICATES: _apply_duplicates,
    FaultType.OUT_OF_RANGE: _apply_out_of_range,
    FaultType.MALFORMED_DATE: _apply_malformed_date,
}

_SHORT_CIRCUIT_TYPES = {FaultType.DELAY, FaultType.HTTP_ERROR, FaultType.TRUNCATED}


async def respond_with_faults(endpoint: EndpointName, records: list[dict]) -> Response:
    active_faults = registry.for_endpoint(endpoint)

    for fault in active_faults:
        if fault.fault_type == FaultType.DELAY:
            await asyncio.sleep(fault.params.get("seconds", 2.0))

    error_fault = next((f for f in active_faults if f.fault_type == FaultType.HTTP_ERROR), None)
    if error_fault is not None:
        status_code = error_fault.params.get("status_code", 503)
        message = error_fault.params.get("message", "Upstream service unavailable")
        registry.consume(endpoint)
        return JSONResponse(status_code=status_code, content={"error": message, "endpoint": endpoint.value})

    for fault in active_faults:
        if fault.fault_type in _SHORT_CIRCUIT_TYPES:
            continue
        applier = ROW_LEVEL_APPLIERS.get(fault.fault_type)
        if applier is not None:
            records = applier(records, fault.params)

    truncated_fault = next((f for f in active_faults if f.fault_type == FaultType.TRUNCATED), None)
    if truncated_fault is not None:
        ratio = truncated_fault.params.get("ratio", 0.6)
        full_body = json.dumps(records)
        cut_body = full_body[: int(len(full_body) * ratio)]
        registry.consume(endpoint)
        return Response(content=cut_body, media_type="application/json")

    registry.consume(endpoint)
    return JSONResponse(content=records)
