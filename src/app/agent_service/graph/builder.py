from functools import partial

from langchain_core.language_models import BaseChatModel
from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from ..notifications import ConsoleNotifier, Notifier
from .nodes import (
    apply_repair_node,
    escalate_node,
    monitor_node,
    quarantine_node,
    repair_node,
    supervisor_node,
    validate_node,
)
from .state import AgentState
from .tools import FetchFn


def build_graph(llm: BaseChatModel, session: Session, fetch_fn: FetchFn, notifier: Notifier | None = None):
    """DI seam: production passes a real ChatAnthropic; tests pass a FakeToolCallingModel
    and a fetch_fn backed by the in-process mock-api TestClient, so the full graph
    topology and routing logic runs with no network call and no API key. `notifier` is
    the same seam for the escalation channel - swap ConsoleNotifier for a Slack/email
    implementation without touching the graph."""
    notifier = notifier or ConsoleNotifier()
    graph = StateGraph(AgentState)
    graph.add_node("monitor", monitor_node)
    graph.add_node("validate", validate_node)
    graph.add_node("repair", partial(repair_node, llm=llm))
    graph.add_node("supervisor", supervisor_node)
    graph.add_node("apply_repair", partial(apply_repair_node, session=session, fetch_fn=fetch_fn))
    graph.add_node("quarantine", partial(quarantine_node, session=session))
    graph.add_node("escalate", partial(escalate_node, session=session, notifier=notifier))

    graph.add_edge(START, "monitor")
    graph.add_conditional_edges(
        "monitor",
        lambda s: "validate" if s["needs_attention"] else "escalate",
        {"validate": "validate", "escalate": "escalate"},
    )
    graph.add_edge("validate", "repair")
    graph.add_edge("repair", "supervisor")
    graph.add_conditional_edges(
        "supervisor",
        lambda s: s["route"],
        {"apply": "apply_repair", "quarantine": "quarantine", "escalate": "escalate"},
    )
    graph.add_edge("apply_repair", END)
    graph.add_edge("quarantine", END)
    graph.add_edge("escalate", END)

    return graph.compile()
