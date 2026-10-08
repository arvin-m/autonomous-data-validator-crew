"""Scripted stand-in for the LLM; it tests the harness and its output is never a result."""

from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agent_service.graph.decisions import (
    CoerceOrBackfillField,
    ProposeSchemaChange,
    QuarantineRecordDecision,
    RetryUpstreamCall,
)


def _decide(prompt: str) -> tuple[str, dict[str, Any]]:
    """Choose the textbook decision from the failure signature, never from the scenario."""
    field = ""
    for line in prompt.splitlines():
        if line.startswith("field="):
            field = line.removeprefix("field=").strip()
            break

    if "failure_category=upstream_instability" in prompt:
        return RetryUpstreamCall.__name__, {
            "confidence": 0.9,
            "rationale": "upstream-level failure, a retry is the cheapest way to find out if it was transient",
        }
    if "Extra inputs are not permitted" in prompt:
        return ProposeSchemaChange.__name__, {
            "proposed_change": f"accept {field or 'the new field'} as an optional field",
            "confidence": 0.85,
            "rationale": "unrecognised field looks like intentional upstream schema evolution",
        }
    if "Input should be a valid number" in prompt or "Input should be a valid integer" in prompt:
        return CoerceOrBackfillField.__name__, {
            "field": field,
            "strategy": "coerce_type",
            "coerce_to_type": "int" if "valid integer" in prompt else "float",
            "confidence": 0.9,
            "rationale": "numeric field arrived as a string; coercion is safe and re-validated",
        }
    return QuarantineRecordDecision.__name__, {
        "confidence": 0.4,
        "rationale": "cannot reconstruct the correct value without inventing data",
    }


class ScriptedToolCallingModel(BaseChatModel):
    """Deterministic and offline. Mirrors ChatAnthropic's bind_tools/tool_calls surface."""

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        prompt = "\n".join(str(m.content) for m in messages)
        name, args = _decide(prompt)
        message = AIMessage(
            content="",
            tool_calls=[{"name": name, "args": args, "id": f"call-{name}", "type": "tool_call"}],
        )
        return ChatResult(generations=[ChatGeneration(message=message)])

    @property
    def _llm_type(self) -> str:
        return "scripted-harness-model"
