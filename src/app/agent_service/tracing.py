"""LangSmith tracing config for the agent graph.

Tracing itself is enabled/disabled globally by the standard LangChain env vars
(LANGSMITH_TRACING, LANGSMITH_API_KEY, LANGSMITH_PROJECT) - LangGraph and
langchain-anthropic pick those up automatically with no code change here. This
module only supplies a per-incident run id (so the resulting trace can be linked
back from an audit log row) and the tags/metadata LangSmith needs to make traces
filterable by entity type and failure category.
"""

import uuid

from langchain_core.runnables import RunnableConfig


def new_trace_id() -> str:
    """A fresh id for one incident's graph run. Generated unconditionally, even when
    tracing is disabled, so every audit log row has a stable identifier that becomes
    a working LangSmith trace link the moment tracing is turned on later."""
    return str(uuid.uuid4())


def invoke_config(trace_id: str, entity_type: str, failure_category: str) -> RunnableConfig:
    """Tags/metadata are known up front (entity type, failure category) and are set
    on the run regardless of whether tracing is enabled - a no-op if it isn't. The
    final decision (repaired/quarantined/escalated) isn't known until the graph
    finishes, so it isn't tagged; it's already visible in the trace's own output,
    since LangSmith records the return value of every traced run."""
    return RunnableConfig(
        run_id=uuid.UUID(trace_id),
        tags=[f"entity_type:{entity_type}", f"failure_category:{failure_category}"],
        metadata={"entity_type": entity_type, "failure_category": failure_category},
    )
