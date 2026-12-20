# Evaluation

The harness injects a fault, runs one pipeline cycle, and compares the outcome with the expected
one. It covers 45 scenarios:

- each of the 11 fault types on all three endpoints
- a temporary version of each upstream fault, which clears before the retry
- one healthy batch per endpoint

Expected outcomes are defined in [`scenarios.py`](../src/app/harness/scenarios.py), with a reason for
each.

| Expected outcome | Faults |
|---|---|
| Repaired | `type_change`, temporary upstream faults |
| Escalated | `add_field`, `rename_field` |
| Quarantined or escalated | All others |
| No incident | Healthy batches |

## Running it

The services must be running.

> [!WARNING]
> The harness deletes all rows from the pipeline's tables before every run.

```bash
docker compose exec agent-service python -m app.harness --repetitions 1
docker compose exec agent-service python -m app.harness --only http_error --repetitions 1
docker compose exec agent-service python -m app.harness --live --repetitions 5
```

The default mode uses a scripted model, which tests the pipeline and the harness without API calls.
Its results say nothing about the quality of the model's decisions. `--live` uses the configured
model and is billed.

Results are saved after each scenario, so an interrupted run keeps what it finished. The file
records the mode, the model, and whether the run completed. Copy it out of the container with:

```bash
docker compose cp agent-service:/app/harness_results.json .
```

The process exits with code 1 if a schema change was applied without approval.

## Metrics

| Metric | Calculated over |
|---|---|
| Repairable faults resolved | Scenarios expected to be repaired |
| Required escalations | Scenarios expected to be escalated |
| Healthy batches flagged | Healthy scenarios |
| Schema changes applied without approval | All runs |
| Mean time to a decision | Runs with a fault |

The harness also prints a comparison with a 45-minute manual fix. That figure is an estimate and is
not used in the published results.
