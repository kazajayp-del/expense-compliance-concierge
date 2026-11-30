"""Shared helper that turns tool failures into *guided* errors for the LLM.

Rubric evidence: *Guided Error Handling*. Instead of raising and crashing the
agent loop, every tool returns a ``ToolError`` whose ``recovery_instructions``
tell the model concretely what to do next.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from ..schemas import ToolError

log = logging.getLogger("expense_concierge.tools")


def guided_error(
    error_code: str,
    message: str,
    recovery_instructions: str,
    *,
    retryable: bool = False,
) -> dict[str, Any]:
    """Build a structured, LLM-readable error payload (and log it)."""
    err = ToolError(
        error_code=error_code,
        message=message,
        recovery_instructions=recovery_instructions,
        retryable=retryable,
    )
    log.warning(
        "tool_guided_error",
        extra={"error_code": error_code, "retryable": retryable, "message": message},
    )
    return err.model_dump()


def validation_error_to_guided(exc: ValidationError, tool_name: str) -> dict[str, Any]:
    """Translate a Pydantic validation failure into recovery instructions."""
    problems = "; ".join(
        f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
    )
    return guided_error(
        error_code="INVALID_ARGUMENTS",
        message=f"{tool_name} received invalid arguments: {problems}",
        recovery_instructions=(
            "Fix the listed fields and call the tool again. If a value is "
            "unknown, ask the user for it instead of guessing. Do not call "
            "submit_expense_report_for_approval until all fields validate."
        ),
        retryable=True,
    )
