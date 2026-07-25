from app.mock_api.faults import EndpointName
from app.validation.statistical import run_statistical_checks


def _healthy_customers(n: int = 10) -> list[dict]:
    return [
        {
            "customer_id": f"CUST-{i:05d}",
            "email": f"person{i}@example.com",
            "loyalty_points": 100,
            "created_at": "2024-01-01T00:00:00",
        }
        for i in range(1, n + 1)
    ]


def test_healthy_batch_produces_no_findings():
    findings = run_statistical_checks(EndpointName.CUSTOMERS, _healthy_customers())
    assert findings == []


def test_null_rate_breach_produces_finding():
    records = _healthy_customers()
    for r in records[:5]:
        r["email"] = None
    findings = run_statistical_checks(EndpointName.CUSTOMERS, records)
    assert any(f.check == "null_rate" and f.field == "email" for f in findings)


def test_out_of_range_value_produces_finding():
    records = _healthy_customers()
    records[0]["loyalty_points"] = -500
    findings = run_statistical_checks(EndpointName.CUSTOMERS, records)
    assert any(f.check == "out_of_range" and f.field == "loyalty_points" for f in findings)


def test_duplicate_natural_key_produces_finding():
    records = _healthy_customers()
    records.append(dict(records[0]))
    findings = run_statistical_checks(EndpointName.CUSTOMERS, records)
    assert any(f.check == "duplicate_id" and f.field == "customer_id" for f in findings)


def test_epoch_int_date_produces_finding():
    records = _healthy_customers()
    records[0]["created_at"] = 1234567890
    records[1]["created_at"] = 1234567890
    findings = run_statistical_checks(EndpointName.CUSTOMERS, records)
    assert any(f.check == "malformed_date_unparseable" and f.field == "created_at" for f in findings)


def test_missing_column_does_not_crash():
    records = _healthy_customers()
    for r in records:
        del r["email"]
    findings = run_statistical_checks(EndpointName.CUSTOMERS, records)
    assert all(f.field != "email" for f in findings)
