import json

from counterfact.agent import EDIT_SCHEMA, FORECAST_SCHEMA
from counterfact.model import ModelReply
from scripts.run_repair_pilot import run_pilot


def test_pilot_reports_a_gain_and_keeps_failed_invocations(tmp_path):
    class Model:
        identity = {"provider": "fixture", "model": "scripted"}
        discount_calls = 0

        def generate(self, instructions, prompt, schema, **kwargs):
            issue = json.loads(prompt)["issue"]
            if schema == FORECAST_SCHEMA and issue.startswith("Cap the discounted total"):
                response = {"plan": "Cap pricing", "forecasts": [{
                    "obligation_id": "user:1", "contradiction": "Wrong lower bound",
                    "evidence": "Run the visible pricing test",
                }]}
            elif schema == EDIT_SCHEMA:
                self.discount_calls += 1
                response = {"edits": [{
                    "path": "shop/pricing.py",
                    "old_text": "return subtotal - discount",
                    "new_text": f"return max(subtotal - discount, {2 - self.discount_calls})",
                }]}
            else:
                response = {}
            return ModelReply(json.dumps(response), "scripted", {"total_tokens": 10})

    output = tmp_path / "pilot"
    report = run_pilot(Model(), output, trials=1, revision="fixture-revision")
    assert report["revision"] == "fixture-revision"
    assert report["runs"] == 3
    assert report["agent_errors"] == 2
    assert report["repairs"] == report["gains"] == 1
    assert report["first_passes"] == 0
    assert report["final_passes"] == 1
    assert report["repair_tokens"] == 10
    assert len(list(output.glob("*.trace.jsonl"))) == 3
    assert len((output / "scores.jsonl").read_text(encoding="utf-8").splitlines()) == 3
