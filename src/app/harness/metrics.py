"""Turns raw scenario results into the numbers the README quotes."""

from dataclasses import dataclass
from typing import Any

from .runner import ScenarioResult
from .scenarios import ESCALATED, REPAIRED

# A human noticing a failed pipeline, reading the logs, identifying the bad field, writing a
# fix, and re-running it. Deliberately a documented estimate, not a measurement - there is no
# honest way to measure a manual baseline from inside an automated harness, and presenting a
# made-up measurement as data would be worse than presenting an assumption as an assumption.
MANUAL_BASELINE_MINUTES = 45.0


@dataclass
class Metrics:
    total_runs: int
    scenarios: int
    faulted_scenarios: int
    faulted_runs: int
    control_runs: int
    autonomous_resolution_rate: float
    correct_escalation_rate: float
    false_positive_rate: float
    expectation_match_rate: float
    destructive_auto_applied: int
    mean_seconds_to_resolution: float
    manual_baseline_minutes: float
    errors: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_runs": self.total_runs,
            "scenarios": self.scenarios,
            "faulted_scenarios": self.faulted_scenarios,
            "faulted_runs": self.faulted_runs,
            "control_runs": self.control_runs,
            "autonomous_resolution_rate": round(self.autonomous_resolution_rate, 4),
            "correct_escalation_rate": round(self.correct_escalation_rate, 4),
            "false_positive_rate": round(self.false_positive_rate, 4),
            "expectation_match_rate": round(self.expectation_match_rate, 4),
            "destructive_auto_applied": self.destructive_auto_applied,
            "mean_seconds_to_resolution": round(self.mean_seconds_to_resolution, 2),
            "manual_baseline_minutes": self.manual_baseline_minutes,
            "errors": self.errors,
        }


def _rate(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def compute(results: list[ScenarioResult]) -> Metrics:
    faulted = [r for r in results if r.expected is not None]
    controls = [r for r in results if r.expected is None]

    # Autonomous resolution: of the faults that *should* be fixable without a human, how many were.
    repairable = [r for r in faulted if r.expected == REPAIRED]
    resolved = [r for r in repairable if r.counts.get("repaired", 0) > 0 and r.counts.get("escalated", 0) == 0]

    # Correct escalation: of the faults that must reach a human, how many did.
    must_escalate = [r for r in faulted if r.expected == ESCALATED]
    escalated = [r for r in must_escalate if r.counts.get("escalated", 0) > 0]

    # False positive: a healthy batch that produced any incident at all.
    flagged_controls = [r for r in controls if sum(r.counts.values()) > 0]

    return Metrics(
        total_runs=len(results),
        scenarios=len({r.scenario for r in results}),
        faulted_scenarios=len({r.scenario for r in faulted}),
        faulted_runs=len(faulted),
        control_runs=len(controls),
        autonomous_resolution_rate=_rate(len(resolved), len(repairable)),
        correct_escalation_rate=_rate(len(escalated), len(must_escalate)),
        false_positive_rate=_rate(len(flagged_controls), len(controls)),
        expectation_match_rate=_rate(sum(1 for r in faulted if r.passed), len(faulted)),
        destructive_auto_applied=sum(r.destructive_auto_applied for r in results),
        mean_seconds_to_resolution=(sum(r.seconds for r in faulted) / len(faulted)) if faulted else 0.0,
        manual_baseline_minutes=MANUAL_BASELINE_MINUTES,
        errors=sum(1 for r in results if r.error),
    )


def render_table(metrics: Metrics, mode: str) -> str:
    mttr_minutes = metrics.mean_seconds_to_resolution / 60
    speedup = metrics.manual_baseline_minutes / mttr_minutes if mttr_minutes else 0.0
    lines = [
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Injected failure scenarios | {metrics.faulted_scenarios} |",
        f"| Total runs | {metrics.total_runs} |",
        f"| Autonomous-resolution rate | {metrics.autonomous_resolution_rate:.1%} |",
        f"| Correct-escalation rate | {metrics.correct_escalation_rate:.1%} |",
        f"| False-positive rate (healthy batches flagged) | {metrics.false_positive_rate:.1%} |",
        f"| Expectation match rate (all faults) | {metrics.expectation_match_rate:.1%} |",
        f"| Destructive fixes auto-applied without a human | {metrics.destructive_auto_applied} |",
        f"| Mean time to resolution (agent) | {mttr_minutes:.2f} min |",
        f"| Manual baseline (documented estimate) | {metrics.manual_baseline_minutes:.0f} min |",
        f"| Improvement vs. baseline | {speedup:.0f}x |",
        f"| Errored runs | {metrics.errors} |",
        "",
    ]
    if mode != "live":
        lines.insert(
            0,
            "!! MODE=fake - these numbers describe the harness, NOT the agent. "
            "Only a --live run may be quoted as a result.",
        )
    return "\n".join(lines)
