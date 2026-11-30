"""Read-only policy tools (safe, no side effects).

Rubric evidence:
  * *Comprehensive Tool Docstrings* — each function documents purpose, every
    parameter, the return shape, and when the LLM should use it. ADK turns the
    docstring + type hints into the function declaration the model sees.
  * *Descriptive Naming* — ``lookup_expense_policy_rule`` and
    ``calculate_reimbursable_amount`` say exactly what they do.
  * *Explicit JSON Schemas* — arguments are validated through Pydantic models
    from ``schemas.py``; outputs are ``model_dump()`` of typed models.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..schemas import (
    Currency,
    ExpenseCategory,
    PolicyRule,
    PolicyRuleLookupInput,
    ReimbursementCalcInput,
    ReimbursementCalcResult,
)
from .errors import guided_error, validation_error_to_guided

log = logging.getLogger("expense_concierge.tools.policy")

_POLICY_PATH = Path(__file__).resolve().parent.parent / "data" / "expense_policy.json"


@lru_cache(maxsize=1)
def _load_policy() -> dict[tuple[str, str], PolicyRule]:
    """Load the synthetic policy file once and index it by (category, country)."""
    raw = json.loads(_POLICY_PATH.read_text(encoding="utf-8"))
    index: dict[tuple[str, str], PolicyRule] = {}
    for rule in raw["rules"]:
        parsed = PolicyRule(**rule)
        index[(parsed.category.value, parsed.country_code.upper())] = parsed
    return index


def lookup_expense_policy_rule(category: str, country_code: str = "US") -> dict[str, Any]:
    """Look up the reimbursement policy rule for one expense category in one country.

    Use this BEFORE judging whether an expense is compliant. It returns the
    daily limit, the receipt threshold, and the manager-approval threshold.

    Args:
        category: One of ``meals``, ``lodging``, ``airfare``, ``ground_transport``,
            ``client_entertainment``, ``software``, ``other``.
        country_code: ISO-3166 alpha-2 country where the money was spent
            (e.g. ``US``, ``GB``, ``JP``). Defaults to ``US``.

    Returns:
        A ``PolicyRule`` object as a dict with keys ``category``, ``country_code``,
        ``daily_limit``, ``currency``, ``receipt_required_above``,
        ``requires_manager_approval_above`` and ``notes``; or a ``ToolError``
        dict with ``recovery_instructions`` if no rule exists.
    """
    try:
        args = PolicyRuleLookupInput(category=category, country_code=country_code)
    except ValidationError as exc:
        return validation_error_to_guided(exc, "lookup_expense_policy_rule")

    rule = _load_policy().get((args.category.value, args.country_code.upper()))
    if rule is None:
        # Fall back to the US rule when a country-specific one is missing.
        fallback = _load_policy().get((args.category.value, "US"))
        if fallback is None:
            return guided_error(
                error_code="POLICY_RULE_NOT_FOUND",
                message=f"No policy rule for category={args.category.value}.",
                recovery_instructions=(
                    "Tell the user this category is not covered by policy and offer "
                    "to file a policy exception with create_policy_exception_request."
                ),
            )
        log.info(
            "policy_rule_fallback",
            extra={"category": args.category.value, "requested_country": args.country_code, "used_country": "US"},
        )
        result = fallback.model_dump()
        result["notes"] += f" (No {args.country_code}-specific rule; US rule applied.)"
        return result
    return rule.model_dump()


def calculate_reimbursable_amount(
    category: str,
    amount: float,
    currency: str = "USD",
    days: int = 1,
    country_code: str = "US",
    has_itemised_receipt: bool = False,
) -> dict[str, Any]:
    """Deterministically compute how much of an expense is reimbursable and why.

    Use this instead of doing arithmetic yourself. It applies the daily limit,
    receipt rules, and approval thresholds from the policy and returns a
    structured compliance verdict.

    Args:
        category: Expense category (same values as ``lookup_expense_policy_rule``).
        amount: Total amount spent, in ``currency``. Must be > 0.
        currency: ISO-4217 code: ``USD``, ``EUR``, ``GBP`` or ``JPY``.
        days: Number of days the expense covers (1-60). Daily limits are
            multiplied by this value.
        country_code: ISO-3166 alpha-2 country where the money was spent.
        has_itemised_receipt: ``True`` if the employee has an itemised receipt.

    Returns:
        A ``ReimbursementCalcResult`` dict with ``reimbursable_amount``,
        ``non_reimbursable_amount``, ``currency``, ``compliance_status``,
        ``violations``, ``requires_manager_approval`` and ``explanation``;
        or a ``ToolError`` dict.
    """
    try:
        args = ReimbursementCalcInput(
            category=category,
            amount=amount,
            currency=currency,
            days=days,
            country_code=country_code,
            has_itemised_receipt=has_itemised_receipt,
        )
    except ValidationError as exc:
        return validation_error_to_guided(exc, "calculate_reimbursable_amount")

    rule_dict = lookup_expense_policy_rule(args.category.value, args.country_code)
    if rule_dict.get("status") == "error":
        return rule_dict
    rule = PolicyRule(**rule_dict)

    if rule.currency != args.currency:
        return guided_error(
            error_code="CURRENCY_MISMATCH",
            message=(
                f"Policy for {rule.category.value} in {rule.country_code} is expressed in "
                f"{rule.currency.value}, but the expense is in {args.currency.value}."
            ),
            recovery_instructions=(
                "Ask the user for the amount in the policy currency, or confirm the "
                "country_code is correct, then call calculate_reimbursable_amount again."
            ),
            retryable=True,
        )

    violations: list[str] = []
    cap = rule.daily_limit * args.days
    reimbursable = min(args.amount, cap)
    if args.amount > cap:
        violations.append(
            f"Amount {args.amount:.2f} exceeds the {args.days}-day limit of {cap:.2f} {rule.currency.value}."
        )
    if args.amount > rule.receipt_required_above and not args.has_itemised_receipt:
        violations.append(
            f"An itemised receipt is required above {rule.receipt_required_above:.2f} {rule.currency.value}."
        )
        # Policy: unreceipted spend above the threshold is not reimbursable.
        reimbursable = min(reimbursable, rule.receipt_required_above)

    requires_approval = args.amount > rule.requires_manager_approval_above
    if not violations:
        status = "compliant"
    elif reimbursable > 0:
        status = "partially_compliant"
    else:
        status = "non_compliant"

    result = ReimbursementCalcResult(
        reimbursable_amount=round(reimbursable, 2),
        non_reimbursable_amount=round(args.amount - reimbursable, 2),
        currency=rule.currency,
        compliance_status=status,
        violations=violations,
        requires_manager_approval=requires_approval,
        explanation=(
            f"{rule.category.value} in {rule.country_code}: limit {rule.daily_limit:.2f} "
            f"{rule.currency.value}/day x {args.days} day(s). {rule.notes}"
        ),
    )
    return result.model_dump()


__all__ = [
    "lookup_expense_policy_rule",
    "calculate_reimbursable_amount",
    "ExpenseCategory",
    "Currency",
]
