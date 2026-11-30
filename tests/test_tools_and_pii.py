"""Unit tests for the deterministic tool layer and PII redaction (no network)."""

from __future__ import annotations

import pytest

from expense_concierge.plugins.pii_redaction import RegexRedactor
from expense_concierge.tools.policy_tools import calculate_reimbursable_amount, lookup_expense_policy_rule
from expense_concierge.tools.submission_tools import create_policy_exception_request, should_require_human_confirmation


# ------------------------------------------------------------------ policy
def test_lookup_returns_rule_for_known_category():
    rule = lookup_expense_policy_rule("meals", "US")
    assert rule["daily_limit"] == 75.0
    assert rule["currency"] == "USD"


def test_lookup_falls_back_to_us_rule_with_note():
    rule = lookup_expense_policy_rule("airfare", "DE")
    assert "US rule applied" in rule["notes"]


def test_lookup_invalid_category_returns_guided_error():
    err = lookup_expense_policy_rule("haircut")
    assert err["status"] == "error"
    assert err["error_code"] == "INVALID_ARGUMENTS"
    assert "recovery_instructions" in err and err["retryable"] is True


def test_calculation_respects_multi_day_cap_and_flags_approval():
    r = calculate_reimbursable_amount("meals", 190, "USD", days=2, has_itemised_receipt=True)
    assert r["reimbursable_amount"] == 150.0
    assert r["non_reimbursable_amount"] == 40.0
    assert r["compliance_status"] == "partially_compliant"
    assert r["requires_manager_approval"] is True


def test_calculation_missing_receipt_limits_to_threshold():
    r = calculate_reimbursable_amount("meals", 60, "USD", has_itemised_receipt=False)
    assert r["reimbursable_amount"] == 25.0
    assert any("receipt" in v.lower() for v in r["violations"])


def test_currency_mismatch_is_guided_and_retryable():
    r = calculate_reimbursable_amount("lodging", 300, "USD", country_code="GB")
    assert r["error_code"] == "CURRENCY_MISMATCH"
    assert r["retryable"] is True


@pytest.mark.parametrize("bad_amount", [0, -5])
def test_non_positive_amount_rejected_by_schema(bad_amount):
    r = calculate_reimbursable_amount("meals", bad_amount)
    assert r["status"] == "error"


# -------------------------------------------------------------- submission
def test_hitl_predicate_triggers_at_threshold():
    from expense_concierge.config import SETTINGS

    t = SETTINGS.hitl_threshold_usd
    items = [{"amount": t * 0.6}, {"amount": t * 0.5}]
    assert should_require_human_confirmation("EMP-00042", "CC-310", items, "trip") is True
    assert should_require_human_confirmation("EMP-00042", "CC-310", [{"amount": t * 0.1}], "lunch") is False


def test_hitl_predicate_is_safe_on_malformed_input():
    assert should_require_human_confirmation("EMP-00042", "CC-310", [{"amount": "lots"}], "x") is True


def test_exception_ticket_requires_meaningful_reason():
    err = create_policy_exception_request("EMP-00042", "software", 120, reason="too short")
    assert err["status"] == "error"
    ok = create_policy_exception_request(
        "EMP-00042", "software", 120, reason="Tool is required for the client deliverable and has no approved equivalent."
    )
    assert ok["status"] == "open" and ok["ticket_id"].startswith("PEX-")


# --------------------------------------------------------------------- pii
def test_regex_redactor_scrubs_common_pii():
    text = "Email me at sam.doe@example.com or +1 (415) 555-0199, card 4111 1111 1111 1111, SSN 123-45-6789."
    out = RegexRedactor().redact(text)
    assert "example.com" not in out
    assert "555-0199" not in out
    assert "4111" not in out
    assert "123-45-6789" not in out
    assert out.count("[REDACTED_") >= 4


def test_redactor_leaves_amounts_alone():
    assert RegexRedactor().redact("Dinner was 42.00 USD on 2026-11-30") == "Dinner was 42.00 USD on 2026-11-30"
