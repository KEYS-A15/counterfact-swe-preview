import difflib
import json
import shutil
from pathlib import Path

import pytest

from counterfact.agent import EDIT_SCHEMA, FORECAST_SCHEMA, append_trace, run_agent
from counterfact.benchmark.repair import evaluate_repair
from counterfact.model import ModelReply


ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT / "examples/sample_repo"
COHORT = ROOT / "benchmarks/repair-development"


@pytest.mark.parametrize(("task", "file", "original", "incomplete", "correct"), [
    (
        "discount-floor", "shop/pricing.py", "return subtotal - discount",
        "return max(subtotal - discount, 1)", "return max(subtotal - discount, 0)",
    ),
    (
        "requested-stock", "shop/inventory.py",
        "def available(stock: int) -> bool:\n    return stock > 0",
        "def available(stock: int, requested: int = 1) -> bool:\n    return stock >= requested",
        "def available(stock: int, requested: int = 1) -> bool:\n    return 0 < requested <= stock",
    ),
    (
        "receipt-currency", "shop/report.py",
        "discount: float) -> str:\n    return f\"Total: {checkout_total",
        "discount: float, *, currency: str = \"\") -> str:\n    return f\"{currency}Total: {checkout_total",
        "discount: float, *, currency: str = \"\") -> str:\n    return f\"Total: {currency}{checkout_total",
    ),
])
def test_development_oracle_distinguishes_correct_and_incomplete_candidates(
    tmp_path, task, file, original, incomplete, correct,
):
    source = (REPO / file).read_text(encoding="utf-8")
    assert original in source

    def attempt(changed):
        diff = difflib.unified_diff(
            source.splitlines(keepends=True), changed.splitlines(keepends=True),
            fromfile=f"a/{file}", tofile=f"b/{file}",
        )
        return {"patch": "".join(diff)}

    traces = tmp_path / "traces.jsonl"
    baseline = attempt(source + "\n# Behavior unchanged.\n")
    first = attempt(source.replace(original, incomplete, 1))
    repair = attempt(source.replace(original, correct, 1))
    traces.write_text(
        json.dumps({"schema_version": 1, "attempts": [baseline]}) + "\n"
        + json.dumps({"schema_version": 1, "attempts": [first, repair]}) + "\n",
        encoding="utf-8",
    )
    report = evaluate_repair(traces, REPO, COHORT / "oracles" / f"{task}.py")
    assert report["unscored_pairs"] == 0
    assert report["rows"][0]["first"]["status"] == "fail"
    assert report["rows"][1]["first"]["status"] == "fail"
    assert report["rows"][1]["final"]["status"] == "pass"
    assert report["gains"] == 1

    repo = tmp_path / "visible_repo"
    shutil.copytree(REPO, repo)
    shutil.copyfile(COHORT / "visible" / f"{task}.py", repo / "tests/test_visible_requirement.py")

    class ScriptedModel:
        identity = {"provider": "scripted", "model": "fixture"}

        def __init__(self):
            self.edits = iter((incomplete, correct))

        def generate(self, instructions, prompt, schema, **kwargs):
            if schema == FORECAST_SCHEMA:
                response = {
                    "plan": "Update the implementation and check the visible requirement.",
                    "forecasts": [{"obligation_id": "user:1", "contradiction": "A partial fix may miss the requirement.",
                                   "evidence": "Run the visible regression test."}],
                }
            else:
                assert schema == EDIT_SCHEMA
                response = {"edits": [{"path": file, "old_text": original, "new_text": next(self.edits)}]}
            return ModelReply(json.dumps(response), "fixture", {"total_tokens": 10})

    issue_file = "receipt-currency-visible" if task == "receipt-currency" else task
    issue = (COHORT / "issues" / f"{issue_file}.txt").read_text(encoding="utf-8")
    trace = run_agent(repo, issue, ScriptedModel(), run_tests=True, max_attempts=2, structured_edits=True)
    assert [attempt.decision for attempt in trace.attempts] == ["revise", "candidate_passed"]
    assert any(node.startswith("tests/test_visible_requirement.py::")
               for node in trace.attempts[0].validation["observed_failures"])
    replay = tmp_path / "actual-loop.jsonl"
    append_trace(replay, trace)
    result = evaluate_repair(replay, repo, COHORT / "oracles" / f"{task}.py")
    assert result["gains"] == 1
    assert result["rows"][0]["repair_tokens"] == 10
