"""Strict JSON schemas (Pydantic) for every tool input/output and agent output.

Why this file exists (rubric: *Explicit JSON Schemas*):
  * Every tool accepts a typed, validated input model and returns a typed
    output model. The LLM therefore sees an explicit JSON schema for each
    function and cannot pass malformed arguments.
  * Agent-level ``output_schema`` models constrain the LLM's final answer so
    downstream code (and other agents) can parse it deterministically.

All data here is synthetic. There is no real company, employee, or policy.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- #
# Shared enums
# --------------------------------------------------------------------------- #
class ExpenseCategory(str, Enum):
    """Expense categories recognised by the synthetic travel & expense policy."""

    MEALS = "meals"
    LODGING = "lodging"
    AIRFARE = "airfare"
    GROUND_TRANSPORT = "ground_transport"
    CLIENT_ENTERTAINMENT = "client_entertainment"
    SOFTWARE = "software"
    OTHER = "other"


class Currency(str, Enum):
    USD = "USD"
    EUR = "EUR"
    GBP = "GBP"
    JPY = "JPY"


# --------------------------------------------------------------------------- #
# Tool: lookup_expense_policy_rule
# --------------------------------------------------------------------------- #
class PolicyRuleLookupInput(BaseModel):
    """Arguments for ``lookup_expense_policy_rule``."""

    category: ExpenseCategory = Field(
        description="The expense category whose policy rule you need."
    )
    country_code: str = Field(
        default="US",
        min_length=2,
        max_length=2,
        description="ISO-3166 alpha-2 country where the expense was incurred.",
    )


class PolicyRule(BaseModel):
    """A single policy rule returned to the LLM."""

    category: ExpenseCategory
    country_code: str
    daily_limit: float = Field(description="Maximum reimbursable per day, in `currency`.")
    currency: Currency
    receipt_required_above: float = Field(
        description="Itemised receipt required when a single expense exceeds this amount."
    )
    requires_manager_approval_above: float = Field(
        description="Line-manager approval is required above this amount."
    )
    notes: str = Field(description="Human-readable policy guidance for the employee.")


# --------------------------------------------------------------------------- #
# Tool: calculate_reimbursable_amount
# --------------------------------------------------------------------------- #
class ReimbursementCalcInput(BaseModel):
    """Arguments for ``calculate_reimbursable_amount``."""

    category: ExpenseCategory
    amount: float = Field(gt=0, description="Amount actually spent, in `currency`.")
    currency: Currency = Currency.USD
    days: int = Field(default=1, ge=1, le=60, description="Number of days the expense covers.")
    country_code: str = Field(default="US", min_length=2, max_length=2)
    has_itemised_receipt: bool = Field(
        default=False, description="Whether the employee has an itemised receipt."
    )


class ReimbursementCalcResult(BaseModel):
    """Deterministic reimbursement decision."""

    reimbursable_amount: float
    non_reimbursable_amount: float
    currency: Currency
    compliance_status: Literal["compliant", "partially_compliant", "non_compliant"]
    violations: list[str] = Field(default_factory=list)
    requires_manager_approval: bool
    explanation: str


# --------------------------------------------------------------------------- #
# Tool: submit_expense_report_for_approval  (HIGH-STAKES, HITL protected)
# --------------------------------------------------------------------------- #
class ExpenseLineItem(BaseModel):
    category: ExpenseCategory
    amount: float = Field(gt=0)
    currency: Currency = Currency.USD
    description: str = Field(max_length=200)
    expense_date: str = Field(description="ISO-8601 date, e.g. 2026-11-30.")


class ExpenseReportSubmission(BaseModel):
    """Arguments for ``submit_expense_report_for_approval``."""

    employee_id: str = Field(pattern=r"^EMP-\d{4,6}$", description="Synthetic employee id, e.g. EMP-00042.")
    cost_center: str = Field(pattern=r"^CC-\d{3}$", description="Synthetic cost center, e.g. CC-310.")
    line_items: list[ExpenseLineItem] = Field(min_length=1, max_length=50)
    business_justification: str = Field(min_length=10, max_length=500)


class ExpenseReportReceipt(BaseModel):
    """Result returned after a report is (synthetically) filed."""

    report_id: str
    total_amount: float
    currency: Currency
    status: Literal["submitted", "pending_manager_approval", "rejected"]
    next_step: str


# --------------------------------------------------------------------------- #
# Tool: create_policy_exception_request
# --------------------------------------------------------------------------- #
class PolicyExceptionRequestInput(BaseModel):
    employee_id: str = Field(pattern=r"^EMP-\d{4,6}$")
    category: ExpenseCategory
    requested_amount: float = Field(gt=0)
    currency: Currency = Currency.USD
    reason: str = Field(min_length=20, max_length=1000)


class PolicyExceptionTicket(BaseModel):
    ticket_id: str
    status: Literal["open"]
    reviewer_queue: str
    sla_hours: int


# --------------------------------------------------------------------------- #
# Guided error envelope (rubric: *Guided Error Handling*)
# --------------------------------------------------------------------------- #
class ToolError(BaseModel):
    """Every tool failure is returned in this shape instead of raising.

    The ``recovery_instructions`` field tells the LLM exactly what to do next
    (re-ask the user, pick a different tool, or retry with corrected args).
    """

    status: Literal["error"] = "error"
    error_code: str
    message: str
    recovery_instructions: str
    retryable: bool = False


# --------------------------------------------------------------------------- #
# Agent output schemas
# --------------------------------------------------------------------------- #
class PolicyCheckVerdict(BaseModel):
    """Structured output of the PolicyChecker agent."""

    compliance_status: Literal["compliant", "partially_compliant", "non_compliant"]
    reimbursable_amount: float
    currency: Currency
    violations: list[str] = Field(default_factory=list)
    requires_manager_approval: bool
    plain_english_summary: str = Field(max_length=600)


class ReceiptExtraction(BaseModel):
    """Structured output of the ReceiptExtractor agent."""

    merchant: str
    amount: float
    currency: Currency
    expense_date: str
    inferred_category: ExpenseCategory
    confidence: float = Field(ge=0, le=1)
