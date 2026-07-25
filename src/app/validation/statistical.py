import os

os.environ.setdefault("GX_ANALYTICS_ENABLED", "False")

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import great_expectations as gx
import pandas as pd
from great_expectations.data_context.types.base import ProgressBarsConfig

from app.mock_api.faults import EndpointName
from app.validation.results import BatchFinding, FailureCategory

_NULL_CHECK_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "email",
    EndpointName.INVENTORY: "reorder_threshold",
    EndpointName.ORDERS: "payment_method",
}
_RANGE_CHECK_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "loyalty_points",
    EndpointName.INVENTORY: "quantity_available",
    EndpointName.ORDERS: "total_amount",
}
_UNIQUE_KEY_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "customer_id",
    EndpointName.INVENTORY: "sku",
    EndpointName.ORDERS: "order_id",
}
_DATE_FIELD: dict[EndpointName, str] = {
    EndpointName.CUSTOMERS: "created_at",
    EndpointName.INVENTORY: "last_restocked_at",
    EndpointName.ORDERS: "order_date",
}

_MIN_PLAUSIBLE_DATE = datetime(2000, 1, 1)

_context = None


def _get_context():
    global _context
    if _context is None:
        _context = gx.get_context(mode="ephemeral")
        _context.variables.progress_bars = ProgressBarsConfig(globally=False)
    return _context


def _coerce_datetime(value: Any):
    if isinstance(value, bool) or isinstance(value, (int, float)):
        # Epoch-int/float dates are always treated as a violation, not decoded
        # into a coincidentally-plausible date.
        return pd.NaT
    return pd.to_datetime(value, errors="coerce")


def _max_plausible_date() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=1)


def run_statistical_checks(entity_type: EndpointName, records: list[dict[str, Any]]) -> list[BatchFinding]:
    """Run Great Expectations batch-level checks: null rate, numeric range, natural-key
    uniqueness, and date sanity. Built fresh per call (not cached per entity) because
    schema-drift faults can rename/drop the exact columns these checks target - a cached
    suite built against one batch's columns would break on the next. Date and numeric
    columns are pre-coerced defensively so a type_change fault elsewhere doesn't crash
    this layer; Pydantic's structural layer is what actually catches type_change."""
    if not records:
        return []

    df = pd.DataFrame(records)
    context = _get_context()
    suffix = uuid.uuid4().hex

    data_source = context.data_sources.add_pandas(f"pandas_{entity_type.value}_{suffix}")
    data_asset = data_source.add_dataframe_asset(name=entity_type.value)
    batch_definition = data_asset.add_batch_definition_whole_dataframe(f"batch_{suffix}")

    suite = context.suites.add(gx.ExpectationSuite(name=f"{entity_type.value}_suite_{suffix}"))
    checks: list[tuple[str, str]] = []

    null_field = _NULL_CHECK_FIELD[entity_type]
    if null_field in df.columns:
        suite.add_expectation(gx.expectations.ExpectColumnValuesToNotBeNull(column=null_field, mostly=0.9))
        checks.append(("null_rate", null_field))

    range_field = _RANGE_CHECK_FIELD[entity_type]
    if range_field in df.columns:
        numeric_col = f"_{range_field}_numeric"
        df[numeric_col] = pd.to_numeric(df[range_field], errors="coerce")
        suite.add_expectation(gx.expectations.ExpectColumnValuesToBeBetween(column=numeric_col, min_value=0))
        checks.append(("out_of_range", range_field))

    unique_field = _UNIQUE_KEY_FIELD[entity_type]
    if unique_field in df.columns:
        suite.add_expectation(gx.expectations.ExpectColumnValuesToBeUnique(column=unique_field))
        checks.append(("duplicate_id", unique_field))

    date_field = _DATE_FIELD[entity_type]
    if date_field in df.columns:
        parsed_col = f"_{date_field}_parsed"
        df[parsed_col] = df[date_field].apply(_coerce_datetime)
        suite.add_expectation(gx.expectations.ExpectColumnValuesToNotBeNull(column=parsed_col, mostly=0.9))
        checks.append(("malformed_date_unparseable", date_field))
        # GX expectations exclude nulls from range checks by default, so this catches a
        # different shape of problem than the not-null check above: a value that parses
        # fine but falls outside a plausible operational date range.
        suite.add_expectation(
            gx.expectations.ExpectColumnValuesToBeBetween(
                column=parsed_col, min_value=_MIN_PLAUSIBLE_DATE, max_value=_max_plausible_date(), mostly=0.9
            )
        )
        checks.append(("malformed_date_implausible", date_field))

    if not checks:
        return []

    batch = batch_definition.get_batch(batch_parameters={"dataframe": df})
    result = batch.validate(
        suite, result_format={"result_format": "COMPLETE", "include_unexpected_rows": True}
    )

    findings = []
    for (check_name, field), expectation_result in zip(checks, result.results):
        if not expectation_result.success:
            findings.append(
                BatchFinding(
                    category=FailureCategory.DATA_QUALITY,
                    check=check_name,
                    field=field,
                    message=f"{check_name} violated on field '{field}'",
                    affected_indices=list(expectation_result.result.get("unexpected_index_list", [])),
                )
            )
    return findings
