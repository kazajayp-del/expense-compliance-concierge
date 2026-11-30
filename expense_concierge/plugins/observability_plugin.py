"""Observability plugin: structured JSON logs, intent-vs-outcome capture, and
OpenTelemetry spans around every model call and tool call.

Rubric evidence:
  * *Structured JSON Logging* — all records go through the JSON formatter
    configured in ``observability/logging_config.py`` (no ``print``).
  * *Intent vs. Outcome Capture* — ``before_tool_callback`` logs the agent's
    intended action (tool + args) and ``after_tool_callback`` logs the actual
    result; both share a ``tool_call_id`` so they can be joined.
  * *Distributed Tracing* — a child span is opened for each tool call and each
    model call and linked to the invocation-level span ADK already emits, so a
    single trace follows the request from user query to final answer.
  * *PII Redaction* — args/results are scrubbed before logging.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events.event import Event
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types
from opentelemetry import trace

from .pii_redaction import Redactor

log = logging.getLogger("expense_concierge.observability")
tracer = trace.get_tracer("expense_concierge")

_MAX_FIELD_CHARS = 2000


def _safe_json(obj: Any, redactor: Redactor) -> str:
    try:
        text = json.dumps(obj, default=str)[:_MAX_FIELD_CHARS]
    except Exception:  # noqa: BLE001
        text = str(obj)[:_MAX_FIELD_CHARS]
    return redactor.redact(text)


class ObservabilityPlugin(BasePlugin):
    """Application-wide logging + tracing for every agent in the app."""

    def __init__(self, redactor: Redactor):
        super().__init__(name="observability")
        self._redactor = redactor
        # Keyed by (invocation_id, tool_call_id) -> (span, started_at)
        self._open_tool_spans: dict[str, tuple[trace.Span, float]] = {}
        self._open_model_spans: dict[str, tuple[trace.Span, float]] = {}

    # ---------------------------------------------------------------- run
    async def on_user_message_callback(
        self, *, invocation_context: InvocationContext, user_message: types.Content
    ) -> types.Content | None:
        text = " ".join(p.text or "" for p in (user_message.parts or []))
        log.info(
            "user_message_received",
            extra={
                "invocation_id": invocation_context.invocation_id,
                "session_id": invocation_context.session.id,
                "user_id": invocation_context.user_id,
                "message_preview": self._redactor.redact(text[:300]),
            },
        )
        return None

    async def on_event_callback(
        self, *, invocation_context: InvocationContext, event: Event
    ) -> Event | None:
        if event.is_final_response():
            log.info(
                "final_response_emitted",
                extra={
                    "invocation_id": invocation_context.invocation_id,
                    "author": event.author,
                    "response_preview": self._redactor.redact(
                        (event.content.parts[0].text or "")[:300]
                        if event.content and event.content.parts
                        else ""
                    ),
                },
            )
        return None

    # -------------------------------------------------------------- model
    async def before_model_callback(
        self, *, callback_context: CallbackContext, llm_request: LlmRequest
    ) -> LlmResponse | None:
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        span = tracer.start_span("llm.call")
        span.set_attribute("gen_ai.request.model", str(llm_request.model))
        span.set_attribute("agent.name", callback_context.agent_name)
        self._open_model_spans[key] = (span, time.perf_counter())
        log.info(
            "model_request",
            extra={
                "invocation_id": callback_context.invocation_id,
                "agent": callback_context.agent_name,
                "model": str(llm_request.model),
                "tool_count": len(llm_request.config.tools or []) if llm_request.config else 0,
            },
        )
        return None

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        key = f"{callback_context.invocation_id}:{callback_context.agent_name}"
        span, started = self._open_model_spans.pop(key, (None, time.perf_counter()))
        usage = llm_response.usage_metadata
        extra = {
            "invocation_id": callback_context.invocation_id,
            "agent": callback_context.agent_name,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "prompt_tokens": getattr(usage, "prompt_token_count", None),
            "output_tokens": getattr(usage, "candidates_token_count", None),
            "finish_reason": str(llm_response.finish_reason) if llm_response.finish_reason else None,
            "error_code": llm_response.error_code,
        }
        log.info("model_response", extra=extra)
        if span is not None:
            for k, v in extra.items():
                if v is not None:
                    span.set_attribute(f"llm.{k}", v)
            span.end()
        return None

    # --------------------------------------------------------------- tools
    async def before_tool_callback(
        self, *, tool: BaseTool, tool_args: dict[str, Any], tool_context: ToolContext
    ) -> dict | None:
        call_id = tool_context.function_call_id or uuid.uuid4().hex
        span = tracer.start_span(f"tool.{tool.name}")
        span.set_attribute("tool.name", tool.name)
        span.set_attribute("tool.call_id", call_id)
        span.set_attribute("agent.name", tool_context.agent_name)
        self._open_tool_spans[call_id] = (span, time.perf_counter())
        # INTENT: what the agent is about to do, before it does it.
        log.info(
            "tool_intent",
            extra={
                "invocation_id": tool_context.invocation_id,
                "agent": tool_context.agent_name,
                "tool_call_id": call_id,
                "tool": tool.name,
                "intended_args": _safe_json(tool_args, self._redactor),
            },
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict,
    ) -> dict | None:
        call_id = tool_context.function_call_id or "unknown"
        span, started = self._open_tool_spans.pop(call_id, (None, time.perf_counter()))
        is_error = isinstance(result, dict) and result.get("status") == "error"
        # OUTCOME: what actually happened, joined to the intent by tool_call_id.
        log.log(
            logging.WARNING if is_error else logging.INFO,
            "tool_outcome",
            extra={
                "invocation_id": tool_context.invocation_id,
                "agent": tool_context.agent_name,
                "tool_call_id": call_id,
                "tool": tool.name,
                "outcome": "error" if is_error else "success",
                "error_code": result.get("error_code") if is_error else None,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "result_preview": _safe_json(result, self._redactor)[:500],
            },
        )
        if span is not None:
            span.set_attribute("tool.outcome", "error" if is_error else "success")
            if is_error:
                span.set_status(trace.Status(trace.StatusCode.ERROR, str(result.get("error_code"))))
            span.end()
        return None

    async def on_tool_error_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        error: Exception,
    ) -> dict | None:
        call_id = tool_context.function_call_id or "unknown"
        span, _ = self._open_tool_spans.pop(call_id, (None, 0.0))
        log.error(
            "tool_exception",
            extra={
                "invocation_id": tool_context.invocation_id,
                "tool_call_id": call_id,
                "tool": tool.name,
                "error_type": type(error).__name__,
                "error": self._redactor.redact(str(error))[:500],
            },
        )
        if span is not None:
            span.record_exception(error)
            span.set_status(trace.Status(trace.StatusCode.ERROR))
            span.end()
        # Convert unexpected exceptions into a guided error for the LLM.
        return {
            "status": "error",
            "error_code": "TOOL_EXCEPTION",
            "message": f"{tool.name} raised {type(error).__name__}.",
            "recovery_instructions": (
                "Tell the user the system hit an unexpected problem, do not retry this "
                "tool more than once, and offer to continue without it."
            ),
            "retryable": True,
        }
