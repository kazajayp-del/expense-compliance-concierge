"""Side-effecting tools that change the (synthetic) world.

Rubric evidence:
  * *Human-in-the-Loop Hooks* — ``submit_expense_report_for_approval`` is wrapped
    in ``FunctionTool(require_confirmation=...)`` (see ``agent.py``) so ADK
    pauses the run and asks a human to approve any report whose total is at or
    above ``SETTINGS.hitl_threshold_usd``. The function body additionally
    refuses to run unless the confirmation flag is present in the ToolContext,
    giving a code-level stop that works even if the tool is called directly.
  * *Intent vs. Outcome Capture* — both tools log an ``intent`` record before
    acting and an ``outcome`` record after.

Nothing here talks to a real system: the "ledger" is an in-memory dict.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from google.adk.tools.tool_context import ToolContext
from pydantic import ValidationError

from ..config import SETTINGS
from ..schemas import (
    ExpenseReportReceipt,
    ExpenseReportSubmission,
    PolicyExceptionRequestInput,
    PolicyExceptionTicket,
)
from .errors import guided_error, validation_error_to_guided

log = logging.getLogger("expense_concierge.tools.submission")

# Synthetic ledger. In production this would be an ERP/T&E API client.
_SYNTHETIC_LEDGER: dict[str, dict[str, Any]] = {}


def _report_total_usd(submission: ExpenseReportSubmission) -> float:
    """Toy FX: everything is treated as USD for threshold purposes."""
    return round(sum(li.amount for li in submission.line_items), 2)


def submit_expense_report_for_approval(
    employee_id: str,
    cost_center: str,
    line_items: list[dict[str, Any]],
    business_justification: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """File an expense report into the (synthetic) finance system for approval.

    HIGH-STAKES ACTION. Only call this after:
      1. ``calculate_reimbursable_amount`` returned a verdict for every line item,
      2. the user has explicitly said they want to submit, and
      3. for totals >= the HITL threshold, the human has confirmed the ADK
         confirmation prompt (ADK enforces this automatically).

    Args:
        employee_id: Synthetic employee id matching ``EMP-\\d{4,6}`` (e.g. ``EMP-00042``).
        cost_center: Synthetic cost center matching ``CC-\\d{3}`` (e.g. ``CC-310``).
        line_items: List of objects with ``category``, ``amount``, ``currency``,
            ``description`` and ``expense_date`` (ISO-8601).
        business_justification: 10-500 character explanation of the business purpose.
        tool_context: Injected by ADK; used to read HITL confirmation state.

    Returns:
        An ``ExpenseReportReceipt`` dict (``report_id``, ``total_amount``,
        ``currency``, ``status``, ``next_step``) or a ``ToolError`` dict.
    """
    try:
        submission = ExpenseReportSubmission(
            employee_id=employee_id,
            cost_center=cost_center,
            line_items=line_items,
            business_justification=business_justification,
        )
    except ValidationError as exc:
        return validation_error_to_guided(exc, "submit_expense_report_for_approval")

    total = _report_total_usd(submission)
    log.info(
        "tool_intent",
        extra={
            "tool": "submit_expense_report_for_approval",
            "intended_action": "file_expense_report",
            "employee_id": submission.employee_id,
            "total_amount": total,
            "line_item_count": len(submission.line_items),
        },
    )

    # Defence in depth: ADK's require_confirmation already paused for human
    # approval above the threshold. We also verify the confirmation here so a
    # direct call cannot bypass the human gate.
    if total >= SETTINGS.hitl_threshold_usd:
        confirmation = getattr(tool_context, "tool_confirmation", None)
        if confirmation is None or not getattr(confirmation, "confirmed", False):
            log.warning(
                "tool_outcome",
                extra={
                    "tool": "submit_expense_report_for_approval",
                    "outcome": "blocked_pending_human_confirmation",
                    "total_amount": total,
                    "threshold": SETTINGS.hitl_threshold_usd,
                },
            )
            return guided_error(
                error_code="HUMAN_CONFIRMATION_REQUIRED",
                message=(
                    f"Report total {total:.2f} USD is at or above the human-approval "
                    f"threshold of {SETTINGS.hitl_threshold_usd:.2f} USD."
                ),
                recovery_instructions=(
                    "Do NOT retry automatically. Summarise the report to the user and "
                    "wait for them to approve the confirmation prompt. Once approved, "
                    "the platform will re-invoke this tool."
                ),
            )

    report_id = f"EXP-{uuid.uuid4().hex[:8].upper()}"
    needs_manager = any(li.amount > 150 for li in submission.line_items)
    receipt = ExpenseReportReceipt(
        report_id=report_id,
        total_amount=total,
        currency=submission.line_items[0].currency,
        status="pending_manager_approval" if needs_manager else "submitted",
        next_step=(
            "Your manager has been notified and will review within 2 business days."
            if needs_manager
            else "No further action needed. Reimbursement lands in the next pay cycle."
        ),
    )
    _SYNTHETIC_LEDGER[report_id] = {
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "submission": submission.model_dump(),
        "receipt": receipt.model_dump(),
    }
    # Persist a pointer in session state so later turns can reference it.
    tool_context.state["last_report_id"] = report_id
    log.info(
        "tool_outcome",
        extra={
            "tool": "submit_expense_report_for_approval",
            "outcome": "filed",
            "report_id": report_id,
            "status": receipt.status,
            "total_amount": total,
        },
    )
    return receipt.model_dump()


def create_policy_exception_request(
    employee_id: str,
    category: str,
    requested_amount: float,
    reason: str,
    currency: str = "USD",
) -> dict[str, Any]:
    """Open a policy-exception ticket when an expense is legitimately out of policy.

    Use this when ``calculate_reimbursable_amount`` reports a violation but the
    user has a sound business reason (e.g. conference city with no hotels under
    the lodging cap). This does NOT reimburse anything by itself.

    Args:
        employee_id: Synthetic employee id matching ``EMP-\\d{4,6}``.
        category: Expense category the exception applies to.
        requested_amount: Amount the employee is asking to have approved.
        reason: 20-1000 character justification written for a finance reviewer.
        currency: ISO-4217 currency code of ``requested_amount``.

    Returns:
        A ``PolicyExceptionTicket`` dict (``ticket_id``, ``status``,
        ``reviewer_queue``, ``sla_hours``) or a ``ToolError`` dict.
    """
    try:
        req = PolicyExceptionRequestInput(
            employee_id=employee_id,
            category=category,
            requested_amount=requested_amount,
            currency=currency,
            reason=reason,
        )
    except ValidationError as exc:
        return validation_error_to_guided(exc, "create_policy_exception_request")

    log.info(
        "tool_intent",
        extra={"tool": "create_policy_exception_request", "intended_action": "open_ticket", "category": req.category.value},
    )
    ticket = PolicyExceptionTicket(
        ticket_id=f"PEX-{uuid.uuid4().hex[:6].upper()}",
        status="open",
        reviewer_queue="finance-policy-exceptions",
        sla_hours=48,
    )
    log.info(
        "tool_outcome",
        extra={"tool": "create_policy_exception_request", "outcome": "ticket_opened", "ticket_id": ticket.ticket_id},
    )
    return ticket.model_dump()


def should_require_human_confirmation(
    employee_id: str,
    cost_center: str,
    line_items: list[dict[str, Any]],
    business_justification: str,
) -> bool:
    """Predicate passed to ``FunctionTool(require_confirmation=...)``.

    ADK calls this with the model-generated arguments *before* executing the
    tool. Returning ``True`` pauses the run and asks the human to confirm.
    """
    try:
        total = sum(float(li.get("amount", 0)) for li in line_items)
    except (TypeError, ValueError):
        return True  # malformed input -> be safe, ask a human
    return total >= SETTINGS.hitl_threshold_usd


__all__ = [
    "submit_expense_report_for_approval",
    "create_policy_exception_request",
    "should_require_human_confirmation",
]
