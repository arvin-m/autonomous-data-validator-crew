# Customizing

## Model

Set `ANTHROPIC_MODEL` to use another Anthropic model. For another provider, add its LangChain
package and change `_default_llm` in [`runner.py`](../src/app/agent_service/runner.py):

```python
from langchain_openai import ChatOpenAI  # uv add langchain-openai


def _default_llm() -> BaseChatModel:
    return ChatOpenAI(model="gpt-4o")
```

The model must support tool calling. One that fails to return a tool call does not raise an error.
Its incidents are quarantined, so run the [evaluation](evaluation.md) after a change.

## Notifications

A notifier is any object with a `send` method. This one posts to a Slack webhook:

```python
import os

import httpx

from app.agent_service.notifications import EscalationNotification


class SlackNotifier:
    def send(self, notification: EscalationNotification) -> None:
        httpx.post(os.environ["SLACK_WEBHOOK_URL"], json={"text": notification.render()})
```

Pass it to `build_graph` in `run_cycle`, in [`runner.py`](../src/app/agent_service/runner.py):

```python
graph = build_graph(llm, session, fetch_records, SlackNotifier())
```

## Upstream API

`MOCK_API_BASE_URL` sets the address. The service expects `/orders`, `/inventory`, and `/customers`
to return JSON arrays that match [`schemas.py`](../src/app/mock_api/schemas.py). Changing a schema
also requires matching changes to the [models](../src/app/storage/models.py) and a migration.

## Tracing

With `LANGSMITH_TRACING=true` and a [LangSmith](https://smith.langchain.com) key, each incident
creates one trace containing every node and the model call. Traces include the example record, so
review the data before enabling tracing.

Runs are tagged with `entity_type:<type>` and `failure_category:<category>`. The trace ID is stored
with each agent decision in the audit log and included in notifications.
