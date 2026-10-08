"""BaseChatModel test double with a working bind_tools(), which langchain-core's fakes lack."""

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
