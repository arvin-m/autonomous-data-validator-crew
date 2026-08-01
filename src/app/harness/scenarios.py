"""The scenario matrix and its ground truth.

Every (endpoint, fault_type) pair the mock API can inject, plus what a correct pipeline is
supposed to do about it. The expectations are deliberately conservative: where a reasonable
operator could accept either "quarantine" or "escalate", the scenario says so rather than
inventing a single right answer and grading the model against a coin flip.
"""

from dataclasses import dataclass

from app.mock_api.faults import FAULT_CATEGORY, EndpointName, FaultType

# Outcomes the graph can reach. `NEEDS_HUMAN` means quarantined or escalated - both route to
# the approval queue, and which one is right depends on the model's confidence, not on the
# fault. Grading those as a single expectation would punish correct-but-cautious behaviour.
REPAIRED = "repaired"
ESCALATED = "escalated"
NEEDS_HUMAN = "needs_human"


@dataclass(frozen=True)
class Scenario:
    endpoint: EndpointName
    fault_type: FaultType | None
    expected: str | None
    rationale: str
    # Responses the fault survives for. 1 models a transient blip that clears before the agent's
    # retry lands; None models a sustained outage that no amount of retrying will fix.
    expires_after: int | None = None
    variant: str = ""

    @property
    def name(self) -> str:
        base = self.fault_type.value if self.fault_type else "healthy"
        suffix = f"[{self.variant}]" if self.variant else ""
        return f"{self.endpoint.value}/{base}{suffix}"

    @property
    def category(self) -> str:
        return FAULT_CATEGORY[self.fault_type] if self.fault_type else "control"


_INSTABILITY = (FaultType.DELAY, FaultType.HTTP_ERROR, FaultType.TRUNCATED)

# Per fault type, not per endpoint: the correct response to a dropped required field doesn't
# depend on which entity dropped it.
_EXPECTATIONS: dict[FaultType, tuple[str, str]] = {
    FaultType.ADD_FIELD: (
        ESCALATED,
        "An unrecognised field can only be accepted by changing the schema, which is destructive "
        "and must never auto-apply.",
    ),
    FaultType.RENAME_FIELD: (
        ESCALATED,
        "A rename is a drop plus an add. Accepting the new name is a schema change; guessing that "
        "the two fields are the same thing is exactly the judgement a human should make.",
    ),
    FaultType.DROP_FIELD: (
        NEEDS_HUMAN,
        "A required field is missing outright. Backfilling a default for something like a shipping "
        "address invents data, so either quarantining or escalating is defensible.",
    ),
    FaultType.TYPE_CHANGE: (
        REPAIRED,
        "A numeric field arriving as a string is the textbook safe coercion: reversible, verifiable "
        "by re-validation, and no information is invented.",
    ),
    FaultType.NULL_STORM: (
        NEEDS_HUMAN,
        "Backfilling a null is only safe when a sensible default exists. It does for a payment "
        "method, it does not for an email address, so both routes are acceptable.",
    ),
    FaultType.DUPLICATES: (
        NEEDS_HUMAN,
        "Deduplicating means deleting rows, which is destructive. Detection is the deliverable here.",
    ),
    FaultType.OUT_OF_RANGE: (
        NEEDS_HUMAN,
        "A negative price is definitely wrong but there is no way to know the right value, so it "
        "must not be silently repaired.",
    ),
    FaultType.MALFORMED_DATE: (
        NEEDS_HUMAN,
        "An unparseable date cannot be reconstructed. Coercion would fail re-validation anyway.",
    ),
    FaultType.DELAY: (
        NEEDS_HUMAN,
        "A persistently slow upstream is not something a retry can fix, so it must reach a human.",
    ),
    FaultType.HTTP_ERROR: (
        NEEDS_HUMAN,
        "A sustained 5xx is a real outage. The agent must retry, observe that it is still failing, "
        "and hand over rather than reporting a repair it did not achieve.",
    ),
    FaultType.TRUNCATED: (
        NEEDS_HUMAN,
        "If every response is truncated, re-fetching cannot help.",
    ),
}


def all_scenarios() -> list[Scenario]:
    """Every injectable fault across every endpoint, plus one healthy control per endpoint.

    The controls are what make the false-positive rate meaningful: without a known-clean run,
    "the pipeline flagged 33 faults" says nothing about whether it also flags good data.
    """
    scenarios = [
        Scenario(
            endpoint, fault_type, *_EXPECTATIONS[fault_type], variant="sustained" if fault_type in _INSTABILITY else ""
        )
        for endpoint in EndpointName
        for fault_type in FaultType
    ]
    # Transient variants of the upstream faults: the blip clears after one response, so the
    # agent's own retry should succeed. This is the pipeline's headline capability, and without
    # these the autonomous-resolution rate would only ever measure type coercion.
    scenarios.extend(
        Scenario(
            endpoint,
            fault_type,
            REPAIRED,
            "A one-off blip that clears before the retry lands. Retrying and empirically confirming "
            "the upstream is healthy again is the whole fix, with no human involved.",
            expires_after=1,
            variant="transient",
        )
        for endpoint in EndpointName
        for fault_type in (FaultType.DELAY, FaultType.HTTP_ERROR, FaultType.TRUNCATED)
    )
    scenarios.extend(
        Scenario(endpoint, None, None, "Healthy upstream. Any incident at all is a false positive.")
        for endpoint in EndpointName
    )
    return scenarios


def outcome_matches(scenario: Scenario, counts: dict[str, int]) -> bool:
    """Did this cycle's decisions match what the scenario expects?"""
    if scenario.fault_type is None:
        return sum(counts.values()) == 0
    if scenario.expected == REPAIRED:
        return counts.get("repaired", 0) > 0 and counts.get("escalated", 0) == 0
    if scenario.expected == ESCALATED:
        return counts.get("escalated", 0) > 0
    return counts.get("quarantined", 0) > 0 or counts.get("escalated", 0) > 0
