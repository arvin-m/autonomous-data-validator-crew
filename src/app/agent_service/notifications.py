"""Escalation notification channel: how the pipeline reaches a human.

"Escalates to a human" is only true if something actually leaves the database. The
`Notifier` protocol is the seam; `ConsoleNotifier` is the one implementation built for
v1 (structured log line, no new dependency). A Slack/email/PagerDuty notifier is a class
with a `send()` method - see the README for the swap.

Only escalations notify. Low-confidence quarantines still queue in `GET /approvals`
without paging anyone, so an alert always means "a human decision is required", not
"a record was parked".
"""

import logging
from dataclasses import asdict, dataclass
from typing import Any, Protocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EscalationNotification:
    """Everything a human needs to act without opening the database or the logs first:
    what broke, what the agent wanted to do about it, why it refused to do it alone,
    and the exact endpoint that resolves it."""

    quarantine_id: int
    entity_type: str
    natural_key: str | None
    record_count: int
    failure_category: str
    check: str
    field: str | None
    message: str
    proposed_action: str | None
    proposed_args: dict[str, Any] | None
    confidence: float
    escalation_reason: str
    trace_id: str | None

    @property
    def approval_endpoint(self) -> str:
        return f"POST /approvals/{self.quarantine_id}/approve"

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["approval_endpoint"] = self.approval_endpoint
        return payload

    def render(self) -> str:
        target = f"{self.entity_type}/{self.natural_key}" if self.natural_key else self.entity_type
        if self.record_count > 1:
            target += f" (+{self.record_count - 1} more record(s) with the same failure)"
        proposed = self.proposed_action or "none (no repair proposal reached)"
        lines = [
            f"ESCALATION #{self.quarantine_id} {target} [{self.failure_category}]",
            f"  detected: {self.check}" + (f" on field '{self.field}'" if self.field else "") + f" - {self.message}",
            f"  agent proposed: {proposed} (confidence {self.confidence:.2f})",
            f"  proposed args: {self.proposed_args}",
            f"  escalated because: {self.escalation_reason}",
            f"  review: GET /approvals, then {self.approval_endpoint} or /reject",
            f"  trace: {self.trace_id}",
        ]
        return "\n".join(lines)


class Notifier(Protocol):
    def send(self, notification: EscalationNotification) -> None: ...


class ConsoleNotifier:
    """Logs at WARNING so it surfaces in `docker compose logs agent-service` under
    uvicorn's default logging config without extra wiring."""

    def send(self, notification: EscalationNotification) -> None:
        logger.warning("%s", notification.render())
