"""Deterministic BaseChatModel test double for the agent graph.

langchain-core's own fake chat models (FakeListChatModel, GenericFakeChatModel) do not
override bind_tools() - it raises NotImplementedError on the base class, only overridden
by real provider integrations like ChatAnthropic. This mirrors the test double LangGraph's
own test suite uses for exactly this reason (libs/prebuilt/tests/model.py in the
langchain-ai/langgraph repo): a fake model whose bind_tools() just records the schema
list, and whose _generate() returns a canned tool call, cycling through a list so a
single instance can serve multiple graph invocations in one test.
"""

import copy
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field


class FakeToolCallingModel(BaseChatModel):
    tool_calls: list[list[dict[str, Any]]] = Field(default_factory=list)
    index: int = 0

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        calls = copy.deepcopy(self.tool_calls[self.index % len(self.tool_calls)])
        self.index += 1
        message = AIMessage(content="", tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=message)])

    @property
    def _llm_type(self) -> str:
        return "fake-tool-calling-model"


def tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "args": args, "id": f"call-{name}", "type": "tool_call"}


class RecordingNotifier:
    """Notifier test double: keeps every escalation notification the graph sent, so tests
    can assert both the count (exactly one per escalation, zero otherwise) and the payload."""

    def __init__(self) -> None:
        self.sent: list[Any] = []

    def send(self, notification: Any) -> None:
        self.sent.append(notification)
