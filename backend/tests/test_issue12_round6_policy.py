"""与 Vitest 共用语义反例以及流程占位用例。"""
import json
from pathlib import Path

import pytest
from app.agents.scenario_checks import review_requirement

CASES = json.loads((Path(__file__).resolve().parents[2] / "docs/Issue12_联调二次返修复验/review-cases.json").read_text("utf8"))


@pytest.mark.parametrize("suggestion,expected,rule,blocked", CASES)
def test_review_policy(suggestion, expected, rule, blocked):
    source = {"suggestion": suggestion, "mode": "assisted", "behavior": "return 'OK'"}
    assert bool(review_requirement(source, {"expected": expected, "rule": rule})) == blocked
