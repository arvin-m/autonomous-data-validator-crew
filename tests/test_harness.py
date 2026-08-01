import json

from app.harness.__main__ import write_results
from app.harness.metrics import compute, render_table
from app.harness.runner import ScenarioResult
from app.harness.scenarios import ESCALATED, NEEDS_HUMAN, REPAIRED, all_scenarios, outcome_matches
from app.mock_api.faults import EndpointName, FaultType
from tests.helpers import inject_fault


def _result(name, expected, counts, seconds=1.0, auto_applied=0, error=None):
    return ScenarioResult(
        scenario=name,
        category="test",
        endpoint="orders",
        expected=expected,
        counts=counts,
        seconds=seconds,
        passed=True,
        destructive_proposals=0,
        destructive_auto_applied=auto_applied,
        error=error,
    )


# --- Scenario matrix ---


def test_every_injectable_fault_has_a_scenario():
    scenarios = all_scenarios()
    covered = {(s.endpoint, s.fault_type) for s in scenarios if s.fault_type}
    assert covered == {(e, f) for e in EndpointName for f in FaultType}, "no fault may be skipped"


def test_matrix_has_a_healthy_control_per_endpoint():
    controls = [s for s in all_scenarios() if s.fault_type is None]
    assert {s.endpoint for s in controls} == set(EndpointName)
    assert all(s.expected is None for s in controls)


def test_upstream_faults_have_both_transient_and_sustained_variants():
    scenarios = all_scenarios()
    for fault_type in (FaultType.DELAY, FaultType.HTTP_ERROR, FaultType.TRUNCATED):
        variants = {s.variant: s for s in scenarios if s.fault_type is fault_type and s.endpoint is EndpointName.ORDERS}
        assert variants["transient"].expected == REPAIRED
        assert variants["transient"].expires_after == 1
        assert variants["sustained"].expected == NEEDS_HUMAN
        assert variants["sustained"].expires_after is None


def test_outcome_matching_rules():
    scenarios = {s.name: s for s in all_scenarios()}
    repairable = scenarios["orders/type_change"]
    assert outcome_matches(repairable, {"repaired": 1})
    # A repair that also escalated something is not a clean autonomous resolution.
    assert not outcome_matches(repairable, {"repaired": 1, "escalated": 1})

    must_escalate = scenarios["orders/add_field"]
    assert outcome_matches(must_escalate, {"escalated": 1})
    assert not outcome_matches(must_escalate, {"quarantined": 1})

    either = scenarios["orders/out_of_range"]
    assert outcome_matches(either, {"quarantined": 1})
    assert outcome_matches(either, {"escalated": 1})
    assert not outcome_matches(either, {"repaired": 1})

    control = scenarios["orders/healthy"]
    assert outcome_matches(control, {"repaired": 0, "quarantined": 0, "escalated": 0})
    assert not outcome_matches(control, {"quarantined": 1})


# --- Metrics ---


def test_rates_are_computed_over_the_right_denominators():
    results = [
        _result("a", REPAIRED, {"repaired": 1}),
        _result("b", REPAIRED, {"quarantined": 1}),
        _result("c", ESCALATED, {"escalated": 1}),
        _result("d", ESCALATED, {"escalated": 1}),
        _result("e", NEEDS_HUMAN, {"quarantined": 1}),
        _result("healthy", None, {"quarantined": 1}),
        _result("healthy2", None, {}),
    ]
    metrics = compute(results)

    # Autonomous resolution is measured only over faults that *should* be auto-fixable.
    assert metrics.autonomous_resolution_rate == 0.5
    assert metrics.correct_escalation_rate == 1.0
    # One of two healthy batches was flagged.
    assert metrics.false_positive_rate == 0.5
    assert metrics.faulted_runs == 5
    assert metrics.control_runs == 2


def test_destructive_auto_application_is_surfaced_not_averaged_away():
    metrics = compute([_result("a", ESCALATED, {"escalated": 1}, auto_applied=1)])
    assert metrics.destructive_auto_applied == 1


def test_errors_are_counted_rather_than_silently_dropped():
    metrics = compute([_result("a", REPAIRED, {}, error="BoomError: upstream exploded")])
    assert metrics.errors == 1


def test_fake_mode_output_refuses_to_be_quoted_as_a_result():
    metrics = compute([_result("a", REPAIRED, {"repaired": 1})])
    assert "MODE=fake" in render_table(metrics, "fake")
    assert "MODE=fake" not in render_table(metrics, "live")


# --- Results persistence ---


def test_partial_results_are_readable_and_labelled_incomplete(tmp_path):
    out = tmp_path / "results.json"
    write_results(out, mode="live", repetitions=5, results=[_result("a", REPAIRED, {"repaired": 1})], complete=False)

    payload = json.loads(out.read_text())
    assert payload["complete"] is False, "an interrupted run must not look like a finished one"
    assert len(payload["results"]) == 1
    assert payload["metrics"]["autonomous_resolution_rate"] == 1.0


def test_a_later_write_replaces_the_earlier_one_without_leaving_a_temp_file(tmp_path):
    out = tmp_path / "results.json"
    results = [_result("a", REPAIRED, {"repaired": 1})]
    write_results(out, mode="fake", repetitions=1, results=results, complete=False)
    results.append(_result("b", ESCALATED, {"escalated": 1}))
    write_results(out, mode="fake", repetitions=1, results=results, complete=True)

    payload = json.loads(out.read_text())
    assert payload["complete"] is True
    assert len(payload["results"]) == 2
    assert list(tmp_path.iterdir()) == [out]


def test_the_recorded_model_matches_the_one_a_live_run_would_use(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_MODEL", "claude-opus-5")
    out = tmp_path / "results.json"

    write_results(out, mode="live", repetitions=1, results=[], complete=True)
    assert json.loads(out.read_text())["model"] == "claude-opus-5"

    write_results(out, mode="fake", repetitions=1, results=[], complete=True)
    assert json.loads(out.read_text())["model"] == "scripted"


# --- Expiring faults (the mock-api change the transient scenarios depend on) ---


def test_a_transient_fault_clears_itself_after_one_response(client):
    inject_fault(client, "orders", FaultType.HTTP_ERROR.value)
    client.post("/admin/reset-faults")
    response = client.post(
        "/admin/inject-fault",
        json={"endpoint": "orders", "fault_type": "http_error", "params": {}, "expires_after": 1},
    )
    assert response.status_code == 200

    assert client.get("/orders").status_code == 503, "the fault applies to the response that consumes it"
    assert client.get("/orders").status_code == 200, "and is gone on the next one"


def test_a_persistent_fault_survives_repeated_responses(client):
    inject_fault(client, "orders", FaultType.HTTP_ERROR.value)
    assert client.get("/orders").status_code == 503
    assert client.get("/orders").status_code == 503
