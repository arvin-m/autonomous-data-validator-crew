from app.mock_api.faults import EndpointName
from app.mock_api.generator import generate_customers, generate_inventory, generate_orders
from app.validation.results import FailureCategory
from app.validation.structural import validate_structural


def _order_record() -> dict:
    customers = generate_customers(1)
    inventory = generate_inventory(3)
    return generate_orders(1, customers, inventory)[0].model_dump(mode="json")


def _customer_record() -> dict:
    return generate_customers(1)[0].model_dump(mode="json")


def test_healthy_record_passes():
    record = _customer_record()
    result = validate_structural(EndpointName.CUSTOMERS, 0, record)
    assert result.passed
    assert result.failures == []


def test_add_field_categorized_as_schema_drift():
    record = _order_record()
    record["discount_code"] = "PROMO-SPRING"
    result = validate_structural(EndpointName.ORDERS, 0, record)
    assert not result.passed
    assert any(f.category == FailureCategory.SCHEMA_DRIFT for f in result.failures)


def test_drop_field_categorized_as_schema_drift():
    record = _order_record()
    del record["shipping_address"]
    result = validate_structural(EndpointName.ORDERS, 0, record)
    assert not result.passed
    assert any(f.category == FailureCategory.SCHEMA_DRIFT for f in result.failures)


def test_rename_field_categorized_as_schema_drift():
    record = _order_record()
    record["total_usd"] = record.pop("total_amount")
    result = validate_structural(EndpointName.ORDERS, 0, record)
    assert not result.passed
    assert any(f.category == FailureCategory.SCHEMA_DRIFT for f in result.failures)


def test_type_change_categorized_as_schema_drift():
    record = _order_record()
    record["total_amount"] = str(record["total_amount"])
    result = validate_structural(EndpointName.ORDERS, 0, record)
    assert not result.passed
    assert any(f.category == FailureCategory.SCHEMA_DRIFT for f in result.failures)


def test_null_storm_on_required_field_categorized_as_data_quality():
    record = _order_record()
    record["payment_method"] = None
    result = validate_structural(EndpointName.ORDERS, 0, record)
    assert not result.passed
    assert any(f.category == FailureCategory.DATA_QUALITY for f in result.failures)


def test_malformed_date_categorized_as_data_quality():
    record = _order_record()
    record["order_date"] = "not-a-date"
    result = validate_structural(EndpointName.ORDERS, 0, record)
    assert not result.passed
    assert any(f.category == FailureCategory.DATA_QUALITY for f in result.failures)
