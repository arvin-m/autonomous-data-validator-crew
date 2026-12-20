# Self-Healing Data Pipeline

A data validation and repair pipeline built on [LangGraph](https://langchain-ai.github.io/langgraph/)
and Claude. It checks batches from an upstream API, uses an LLM agent to choose a response to each
failure, applies safe fixes after verifying them, and sends destructive changes to a person for
approval.

https://github.com/user-attachments/assets/58f1c503-009a-462e-bfea-a2d226edb5ac

*Full demo, including the LangSmith trace. The terminal section is sped up.*

## Features

- **Two validation layers:** Pydantic checks each record against its schema. Great Expectations
  checks the batch for nulls, duplicates, out-of-range values, and bad dates.
- **LLM repair decisions:** the model picks one of four typed actions: retry, fix a field,
  quarantine, or propose a schema change.
- **Replaceable model:** Claude is the default. Any LangChain chat model with tool calling can be
  used in its place.
- **Verified repairs:** a fixed record is validated again before it is stored, and a retry counts
  only if the original failure is gone.
- **Human approval:** schema changes always go to a reviewer. No code path applies one
  automatically.
- **Incident grouping:** records that fail in the same way become one incident, with one model call
  and one review item.
- **Audit log:** each agent and reviewer decision is recorded with its outcome and confidence.
- **Fault injection:** a mock upstream API produces schema drift, bad data, and outages on demand.
- **Tracing:** agent runs can be traced in LangSmith.

## Architecture

```mermaid
flowchart TB
    up["Upstream API (mock)"] --> check["Validation"]
    check -->|"healthy records"| db[("Postgres")]
    check -->|"incidents"| agent

    subgraph agent["LangGraph agent"]
        repair["Repair (LLM)"] --> sup["Supervisor"]
        sup -->|"safe fix"| apply["Apply and verify"]
        sup -->|"low confidence"| quar["Quarantine"]
        sup -->|"schema change"| esc["Escalate"]
        apply -->|"not verified"| quar
    end

    apply -->|"fixed records"| db
    quar -->|"review item"| db
    esc -->|"review item"| db
    esc --> note["Notification"]
    db <--> review["Approval API"]
```

Only the repair step calls the model. Postgres holds the records, the review queue, and the audit
log. The [design notes](docs/design.md) cover each step, the approval rules, and the current limits.

## Getting started

Requires Docker with Compose and an [Anthropic API key](https://platform.claude.com/settings/keys).

```bash
cp .env.example .env
```

Set `ANTHROPIC_API_KEY` in `.env`, then start the services. The agent service creates the database
tables when it starts.

```bash
docker compose up --build --detach --wait
```

Run the demo, which clears the database and makes two model calls:

```bash
./scripts/demo.sh
```

Or, starting from an empty database, run the steps by hand:

```bash
# Add an unexpected field to every order
curl -X POST http://localhost:8000/admin/inject-fault \
  -H 'Content-Type: application/json' \
  -d '{"endpoint": "orders", "fault_type": "add_field"}'

# Fetch, validate, and handle the batch
curl -X POST 'http://localhost:8001/run-cycle?entity_type=orders'
# {"orders": {"repaired": 0, "quarantined": 0, "escalated": 1}}

# Review the proposal, then approve it using its id
curl http://localhost:8001/approvals
curl -X POST http://localhost:8001/approvals/1/approve

# Clear the injected fault
curl -X POST http://localhost:8000/admin/reset-faults
```

> [!WARNING]
> The APIs have no authentication and the database uses a default password. Compose publishes
> every port on `127.0.0.1` only. Add authentication before exposing the services to a network.

## How it works

1. **Fetch:** the agent service requests a batch of orders, inventory, or customers.
2. **Validate:** the response is checked first, then each record, then the batch as a whole.
   Failures are grouped into incidents.
3. **Decide:** for each incident, the model returns an action, a confidence score, and a reason.
4. **Route:** the supervisor applies the rules below. It does not call the model.
5. **Record:** the result is written to the audit log. Quarantined and escalated incidents join the
   review queue, and escalations also send a notification.

| Action | Handling |
|---|---|
| Retry the request | Always attempted, then checked against the original failure |
| Fix a field | Applied at or above the confidence threshold, then validated again |
| Quarantine | Sent to the review queue |
| Change the schema | Always escalated, at any confidence |

Records that pass every check are stored before the agent runs. The others are stored when a repair
succeeds or a reviewer approves a fix. A record that already exists is updated.

### Faults

Each fault works on all three endpoints and stays active until reset, or for N responses with
`"expires_after": N`.

| Category | Fault types |
|---|---|
| Schema drift | `add_field`, `rename_field`, `drop_field`, `type_change` |
| Data quality | `null_storm`, `duplicates`, `out_of_range`, `malformed_date` |
| Upstream instability | `delay`, `http_error`, `truncated` |

### API

| Service | Endpoint | Purpose |
|---|---|---|
| Agent, port 8001 | `POST /run-cycle` | Process one entity type, or all three |
| Agent | `GET /approvals` | List review items; filter with `?status=` |
| Agent | `POST /approvals/{id}/approve` | Verify and apply the proposed fix |
| Agent | `POST /approvals/{id}/reject` | Close the item without applying it |
| Agent | `POST /approvals/{id}/rollback` | Deactivate an approved schema change |
| Mock, port 8000 | `POST /admin/inject-fault` | Start a fault |
| Mock | `POST /admin/reset-faults` | Clear faults |
| Mock | `GET /admin/faults` | List active faults |

## Results

Measured with `claude-sonnet-5` over 45 scenarios, each run five times. The data is in
[`harness_results.live.json`](harness_results.live.json).

| Metric | Value |
|---|---|
| Total runs | 225 |
| Repairable faults resolved without a person | 100% |
| Faults requiring escalation that were escalated | 100% |
| Healthy batches flagged | 0% |
| Schema changes applied without approval | 0 |
| Mean time to a decision | 7.9 s |

The scenarios use generated data and injected faults. [Evaluation](docs/evaluation.md) describes
them, how each metric is calculated, and how to run the harness.

## Configuration

Set in `.env`. Defaults are the values in [`.env.example`](.env.example).

| Variable | Default | Effect |
|---|---|---|
| `ANTHROPIC_API_KEY` | required | Key for model calls |
| `ANTHROPIC_MODEL` | `claude-sonnet-5` | Anthropic model with tool calling |
| `CONFIDENCE_THRESHOLD` | `0.8` | Lowest confidence at which a field fix is applied |
| `LANGSMITH_TRACING` | `false` | Sends traces to LangSmith when `true`; needs a key |
| `LANGSMITH_API_KEY` | empty | Key for LangSmith |
| `LANGSMITH_PROJECT` | `self-healing-pipeline` | Project that receives the traces |
| `DATABASE_URL` | Compose database | SQLAlchemy connection string |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `pipeline` | Compose database settings; must match `DATABASE_URL` |
| `MOCK_API_BASE_URL` | `http://mock-api:8000` | Address of the upstream API |

## Customizing

The model, the upstream fetch function, and the notifier are passed into `build_graph`. Any
LangChain chat model with tool calling can replace the default:

```python
from langchain_openai import ChatOpenAI  # uv add langchain-openai

run_cycle(EndpointName.ORDERS, llm=ChatOpenAI(model="gpt-4o"))
```

[Customizing](docs/customizing.md) covers changing the model, sending escalations to Slack, and
tracing.

## Project layout

```
src/app/
  mock_api/          Upstream API with fault injection
  validation/        Response, schema, and batch checks
  agent_service/
    graph/           LangGraph nodes, decision schemas, and tools
    runner.py        Fetches, validates, groups incidents, and runs the graph
    approvals.py     Approve, reject, and roll back
    notifications.py Escalation notifications
  storage/           SQLAlchemy models and queries
  harness/           Evaluation scenarios and metrics
alembic/             Database migrations
scripts/demo.sh      End-to-end demo
tests/               Test suite
docs/                Design, evaluation, and customization guides
```

## Development

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

Tests use SQLite and a scripted model. They need no API key or Docker. The services run code built
into the image, so rebuild with `docker compose up --build` after a change.

## Documentation

- [Design](docs/design.md)
- [Evaluation](docs/evaluation.md)
- [Customizing](docs/customizing.md)

## License

[MIT](LICENSE)
