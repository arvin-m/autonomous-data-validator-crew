# Design

## Validation

Checks run in three stages, and none of them calls the model.

| Stage | Checks | Tool |
|---|---|---|
| Response | HTTP status, response time over 1 second, valid JSON | Python |
| Record | Missing or unexpected fields, wrong types | Pydantic |
| Batch | Null rate, duplicate keys, negative values, invalid dates | Great Expectations |

A response failure stops the cycle's remaining checks, because there is no reliable data to
validate. Schemas forbid unknown fields. The monetary and points fields used by the type-change
fault are strict, so a number that arrives as a string is reported and not converted silently.

## Storing records

Records that no check flagged are stored before the agent runs, so one bad record does not hold back
the rest. If a batch failure cannot be tied to specific records, none of the batch is stored. Every
copy of a duplicated record is held back.

Records are inserted or updated by key. Each row keeps the time it was last loaded.

## Incidents

Records that share a failure category, check, field, and message form one incident. An upstream
change that breaks all 200 orders needs one model call and one review item. Different failures in
the same batch stay separate.

The model receives one record as an example, plus the number of affected records. Its decision
applies to the whole group.

## Agent graph

| Node | Responsibility |
|---|---|
| `monitor` | Accepts the incident, or escalates it if the repair limit is reached |
| `validate` | Adds the exact validation errors to the incident's reasoning trace |
| `repair` | Calls the model, which must answer with one of four typed tools |
| `supervisor` | Chooses the route from the action and its confidence |
| `apply_repair` | Runs the fix and verifies it |
| `quarantine` | Adds the incident to the review queue |
| `escalate` | Adds the incident to the review queue and sends a notification |

Each incident gets one repair attempt per cycle. If the model returns no tool call, the incident is
quarantined with a confidence of 0.

## Approval rules

- **Schema changes** are always escalated. There is no function that applies one from the agent
  graph, so a routing error cannot apply one either.
- **Field fixes** change data, so they must meet `CONFIDENCE_THRESHOLD`. Below it, they are
  quarantined with the proposed fix attached.
- **Retries** change nothing and are verified, so they are exempt from the threshold.

## Verification

- A field fix is validated for every record in the group. Records that still fail are quarantined,
  and the incident is reported as `quarantined`.
- A retry for a response failure succeeds if the new response is healthy. A retry for a data failure
  also requires the new batch to pass validation, because an upstream can return status 200 with the
  same bad data.
- After a successful retry, the cycle fetches the batch once more and processes it normally.

## Review queue

`GET /approvals` lists pending items. Approving one runs the proposed fix again and verifies it. If
any record in the group still fails, nothing is stored and the request returns 422.

A stored record that was loaded after the review item was created is left unchanged, so a late
approval does not replace newer data.

Approving a schema change adds the field to `schema_overrides`. Later batches may contain that field
and are not escalated for it. Its value is dropped, since the tables have no column for it. Rolling
back makes the field unexpected again and does not delete stored records.

## Notifications

Escalations send one notification with the failure, the proposed action, the reason, and the review
endpoint. The default notifier writes it to the service log:

```bash
docker compose logs agent-service
```

Quarantined items do not send one. They appear only in the review queue.

## Limits

- Only added fields can be approved. Approving a renamed or removed field fails verification, because
  the stored schema still requires the original.
- Approving a retry from the review queue confirms that the upstream has recovered. The next cycle
  loads the batch.
- Batch and response incidents have no single record to keep, so their review items hold a
  description of the failure.
- Cycles run on request. There is no scheduler.
- The APIs have no authentication.
