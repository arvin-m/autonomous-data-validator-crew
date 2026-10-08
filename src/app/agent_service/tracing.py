"""Per-incident run ids and tags for LangSmith; tracing is enabled by LangChain env vars."""

import uuid

from langchain_core.runnables import RunnableConfig


def new_trace_id() -> str:
    """Fresh run id, generated even with tracing off so every audit row carries one."""
    return str(uuid.uuid4())


def invoke_config(trace_id: str, entity_type: str, failure_category: str) -> RunnableConfig:
    """Run config: trace id as run_id, plus entity-type and failure-category tags."""
    return RunnableConfig(
        run_id=uuid.UUID(trace_id),
        tags=[f"entity_type:{entity_type}", f"failure_category:{failure_category}"],
        metadata={"entity_type": entity_type, "failure_category": failure_category},
    )
