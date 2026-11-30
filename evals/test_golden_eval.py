"""Golden-dataset regression harness (rubric: *Automated Evaluation Suites*).

Two layers so the suite is useful both offline and online:

1. **Deterministic layer (always runs, no network, no API key):** replays the
   tool call pinned in each golden case against the real tool functions and
   asserts the exact verdict. Any policy or arithmetic regression fails CI.

2. **End-to-end layer (opt-in, ``RUN_E2E_EVALS=1`` + credentials):** runs the
   full multi-agent app through the ADK ``Runner`` with in-memory services and
   checks ``must_mention`` / ``must_not_mention`` on the final answer. This is
   the "LLM-as-judge-lite" behavioural check described in the Agent Ops
   section of the course; swap the substring checks for
   ``google.adk.evaluation.AgentEvaluator`` rubrics when you have a judge model
   budget.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from expense_concierge.tools import policy_tools

GOLDEN = json.loads((Path(__file__).parent / "golden_dataset.json").read_text())
CASES = GOLDEN["cases"]

_TOOLS = {
    "calculate_reimbursable_amount": policy_tools.calculate_reimbursable_amount,
    "lookup_expense_policy_rule": policy_tools.lookup_expense_policy_rule,
}


# --------------------------------------------------------------------------- #
# Layer 1: deterministic tool regression
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("case", [c for c in CASES if c["tool_call"]], ids=lambda c: c["id"])
def test_tool_verdict_matches_golden(case):
    fn = _TOOLS[case["tool_call"]["name"]]
    result = fn(**case["tool_call"]["args"])
    for key, expected in case["expected_tool_result"].items():
        assert result.get(key) == expected, (
            f"{case['id']}: {key} expected {expected!r}, got {result.get(key)!r}\nfull={result}"
        )


def test_golden_dataset_is_well_formed():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)), "duplicate case ids"
    for c in CASES:
        assert c["user_prompt"]
        assert isinstance(c["must_mention"], list)
        assert isinstance(c["must_not_mention"], list)


# --------------------------------------------------------------------------- #
# Layer 2: end-to-end behavioural eval (opt-in)
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(os.getenv("RUN_E2E_EVALS") != "1", reason="set RUN_E2E_EVALS=1 with credentials")
@pytest.mark.asyncio
@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
async def test_end_to_end_behaviour(case):
    from main import build_app, chat_once

    _, runner, consolidation = build_app(for_tests=True)
    try:
        answer = await chat_once(runner, "EMP-00042", f"eval-{case['id']}", case["user_prompt"])
    finally:
        await consolidation.drain()
        await runner.close()

    lowered = answer.lower()
    for needle in case["must_mention"]:
        assert needle.lower() in lowered, f"{case['id']}: expected '{needle}' in answer:\n{answer}"
    for needle in case["must_not_mention"]:
        assert needle.lower() not in lowered, f"{case['id']}: forbidden '{needle}' in answer:\n{answer}"
