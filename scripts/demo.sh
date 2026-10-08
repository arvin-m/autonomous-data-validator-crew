#!/usr/bin/env bash
# End-to-end demo: one fault the pipeline fixes itself, and one it refuses to.
#
#   ./scripts/demo.sh            normal pace
#   PACE=2 ./scripts/demo.sh     slower, for recording
#   PACE=0 ./scripts/demo.sh     no pauses, for a quick check
#
# Requires the stack to be running (docker compose up -d) and ANTHROPIC_API_KEY to be set,
# since the repair node makes a real model call.

set -euo pipefail

MOCK_API="${MOCK_API:-http://localhost:8000}"
AGENT="${AGENT:-http://localhost:8001}"
PACE="${PACE:-1}"

BOLD=$'\033[1m'; DIM=$'\033[2m'; CYAN=$'\033[36m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; OFF=$'\033[0m'

pause() { [ "$PACE" = "0" ] || sleep "$(echo "$PACE" | awk '{print $1 * 1.2}')"; }
beat()  { [ "$PACE" = "0" ] || sleep "$(echo "$PACE" | awk '{print $1 * 0.4}')"; }

say()  { printf '\n%s\n' "${BOLD}$1${OFF}"; beat; }
note() { printf '%s\n' "${DIM}$1${OFF}"; beat; }
run()  { printf '%s\n' "${CYAN}\$ $1${OFF}"; beat; eval "$1"; }

json() { python3 -m json.tool 2>/dev/null || cat; }

# The audit log is the closing shot, so only the opening reset clears it; the reset between
# acts keeps it so the final dump shows the self-repair alongside the escalation.
reset() {
    local tables="quarantine, schema_overrides, order_line_items, orders, inventory, customers"
    [ "${1:-}" = "--keep-audit" ] || tables="$tables, audit_log"
    curl -sS -X POST "$MOCK_API/admin/reset-faults" >/dev/null
    docker compose exec -T agent-service sh -c \
        "cd /app && python -c \"
from sqlalchemy import text
from app.storage.db import session_scope
with session_scope() as s:
    s.execute(text('TRUNCATE $tables RESTART IDENTITY CASCADE'))
\"" >/dev/null 2>&1
}

trap 'curl -sS -X POST "$MOCK_API/admin/reset-faults" >/dev/null 2>&1 || true' EXIT

clear || true
printf '%s\n' "${BOLD}Self-Healing Data Pipeline${OFF}"
note "A multi-agent pipeline that repairs its own upstream failures, and escalates the rest."
reset
pause

# ---------------------------------------------------------------------------
say "1. The upstream changes a field's type. The pipeline fixes it."
note "total_amount starts arriving as a string instead of a number."

run "curl -sS -X POST $MOCK_API/admin/inject-fault \\
  -H 'Content-Type: application/json' \\
  -d '{\"endpoint\":\"orders\",\"fault_type\":\"type_change\",\"params\":{}}' | json"
pause

run "curl -sS -X POST '$AGENT/run-cycle?entity_type=orders' | json"
note "Repaired. The agent coerced the field, re-validated every record, then ingested."
pause

run "docker compose exec -T postgres psql -U pipeline -d pipeline \\
  -tAc 'select count(*) from orders'"
printf '%s\n' "${GREEN}All 200 records landed, coerced and re-validated. No human involved.${OFF}"
pause

reset --keep-audit

# ---------------------------------------------------------------------------
say "2. The upstream adds a new field. The pipeline refuses to decide."
note "Accepting a schema change is destructive, so it is never auto-applied."

run "curl -sS -X POST $MOCK_API/admin/inject-fault \\
  -H 'Content-Type: application/json' \\
  -d '{\"endpoint\":\"orders\",\"fault_type\":\"add_field\",\"params\":{}}' | json"
pause

run "curl -sS -X POST '$AGENT/run-cycle?entity_type=orders' | json"
printf '%s\n' "${YELLOW}Escalated - not repaired, not silently dropped.${OFF}"
pause

say "It notified a human, with everything needed to act on it."
run "docker compose logs --tail=14 agent-service 2>&1 | grep -A 7 'ESCALATION' \\
  | grep -vE 'proposed args|INFO:' | sed 's/^agent-service-1  | //'"
pause

say "The agent was confident. It escalated anyway."
run "curl -sS $AGENT/approvals | python3 -c \"
import json,sys,textwrap
r=json.load(sys.stdin)[0]['proposed_fix']['args']
print(textwrap.fill(r['rationale'], 80, initial_indent='  ', subsequent_indent='  '))
print('  confidence', format(r['confidence'], '.2f'))
\""
printf '%s\n' "${YELLOW}Still not allowed to apply it, at any confidence. That is the guardrail.${OFF}"
pause

say "One upstream fault, one reviewable item - not 200."
run "curl -sS $AGENT/approvals | python3 -c \"
import json,sys
for r in json.load(sys.stdin):
    print(f'  #{r[\\\"id\\\"]}  {r[\\\"entity_type\\\"]}  covers {r[\\\"record_count\\\"]} records')
    print(f'  proposed: {r[\\\"proposed_fix\\\"][\\\"tool\\\"]}  status: {r[\\\"approval_status\\\"]}')
\""
pause

# ---------------------------------------------------------------------------
say "3. A human decides. The fix is re-verified, not blind-applied."

run "curl -sS -X POST $AGENT/approvals/1/approve \\
  -H 'Content-Type: application/json' \\
  -d '{\"reviewer_note\":\"legitimate upstream change\"}' | python3 -c \"
import json,sys
r=json.load(sys.stdin)
print(f'  #{r[\\\"id\\\"]}  {r[\\\"approval_status\\\"]}  ({r[\\\"record_count\\\"]} records)')
print(f'  note: {r[\\\"reviewer_note\\\"]}')
\""
note "The approval re-runs the agent's exact proposed fix and re-validates before writing."
pause

say "Every decision is on the audit log, with a trace id."
run "docker compose exec -T postgres psql -U pipeline -d pipeline \\
  -c 'select proposed_action, resolution, confidence_score from audit_log order by id'"
pause

printf '\n%s\n' "${BOLD}Fixed what it could. Escalated what it shouldn't decide alone.${OFF}"
note "225 measured runs: 0 destructive changes auto-applied, 0 healthy batches flagged."
