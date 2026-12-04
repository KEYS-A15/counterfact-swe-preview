from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from counterfact.agent import EDIT_SCHEMA, FORECAST_SCHEMA, PATCH_SCHEMA, append_trace, run_agent
from counterfact.cli import main
from counterfact.model import ModelReply


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = PROJECT / "examples" / "sample_repo"
PATCH = (PROJECT / "examples" / "discount-regression.patch").read_text(encoding="utf-8")


class FakeModel:
    identity = {"provider": "fake", "model": "requested-model"}

    def __init__(
        self, proposal: dict[str, object], *,
        truncate_forecast: bool = False, truncate_patch: bool = False,
    ) -> None:
        self.proposal = proposal
        self.truncate_forecast = truncate_forecast
        self.truncate_patch = truncate_patch
        self.calls: list[dict[str, object]] = []

    def generate(
        self, instructions: str, prompt: str, schema: dict[str, object], *,
        seed: int = 0, temperature: float = 0.0,
    ) -> ModelReply:
        self.calls.append({
            "instructions": instructions,
            "prompt": prompt,
            "schema": schema,
            "seed": seed,
            "temperature": temperature,
        })
        if schema == FORECAST_SCHEMA:
            response = {key: self.proposal[key] for key in ("plan", "forecasts")}
        elif schema == PATCH_SCHEMA:
            response = {"patch": self.proposal["patch"]}
        elif schema == EDIT_SCHEMA:
            response = {"edits": self.proposal["edits"]}
        else:
            raise AssertionError(f"Unexpected schema: {schema}")
        return ModelReply(
            json.dumps(response), "resolved-model",
            {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30},
            truncated=(self.truncate_forecast and schema == FORECAST_SCHEMA)
            or (self.truncate_patch and schema == PATCH_SCHEMA),
        )


def proposal(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "plan": "Change the arithmetic and verify callers.",
        "forecasts": [{
            "obligation_id": "user:1",
            "contradiction": "Existing callers may still expect subtraction.",
            "evidence": "Run tests that reach discounted_total.",
        }],
        "patch": PATCH,
    }
    value.update(overrides)
    return value


def test_agent_attempt_bounds_source_and_revises_failed_candidate() -> None:
    model = FakeModel(proposal())
    original = (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8")

    trace = run_agent(
        EXAMPLE, "Discounts must remain subtractive.", model,
        run_tests=True, seed=4, temperature=0.1, source_budget_chars=500,
    )

    forecast_prompt = json.loads(str(model.calls[0]["prompt"]))
    patch_prompt = json.loads(str(model.calls[1]["prompt"]))
    assert model.calls[0]["schema"] == FORECAST_SCHEMA
    assert model.calls[1]["schema"] == PATCH_SCHEMA
    assert forecast_prompt["obligations"] == [{
        "id": "user:1", "text": "Discounts must remain subtractive.", "source": "user",
    }]
    assert "repository_source" not in forecast_prompt
    assert len(patch_prompt["repository_source"]) <= 500
    assert trace.status == "ok"
    assert trace.decision == "revise"
    assert trace.model == "resolved-model"
    assert trace.usage == {"input_tokens": 40, "output_tokens": 20, "total_tokens": 60}
    assert len(trace.prompt_sha256) == 2
    assert all(len(value) == 64 for value in trace.prompt_sha256)
    assert "shop/pricing.py" in trace.inspected_files
    assert trace.impact and len(trace.impact["candidate_tests"]) == 3
    assert trace.validation and trace.validation["return_code"] == 1
    assert (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8") == original


def test_agent_attempt_retains_malformed_forecast_as_error() -> None:
    model = FakeModel(proposal(forecasts=[{
        "obligation_id": "invented:1",
        "contradiction": "Something changes.",
        "evidence": "Inspect it.",
    }]))

    trace = run_agent(EXAMPLE, "Keep existing behavior.", model)

    assert trace.status == "error"
    assert trace.decision == "error"
    assert trace.error and "unknown obligation" in trace.error
    assert trace.impact is None


def test_agent_attempt_rejects_empty_issue_before_model_call() -> None:
    model = FakeModel(proposal())

    with pytest.raises(ValueError, match="issue"):
        run_agent(EXAMPLE, "  ", model)

    assert model.calls == []


@pytest.mark.parametrize(
    ("options", "message", "calls"),
    [
        ({"truncate_forecast": True}, "Model forecast was truncated", 1),
        ({"truncate_patch": True}, "Model patch was truncated", 2),
    ],
)
def test_agent_attempt_stops_after_truncated_reply(
    options: dict[str, bool], message: str, calls: int,
) -> None:
    model = FakeModel(proposal(), **options)

    trace = run_agent(EXAMPLE, "Keep existing behavior.", model)

    assert trace.status == "error"
    assert trace.error == message
    assert len(model.calls) == calls


def test_append_trace_keeps_every_attempt(tmp_path: Path) -> None:
    valid = run_agent(EXAMPLE, "Keep existing behavior.", FakeModel(proposal()))
    invalid = run_agent(
        EXAMPLE, "Keep existing behavior.", FakeModel(proposal(patch="--- a/../secret\n+++ b/../secret\n")),
    )
    destination = tmp_path / "traces" / "attempts.jsonl"

    append_trace(destination, valid)
    append_trace(destination, invalid)

    rows = [json.loads(line) for line in destination.read_text(encoding="utf-8").splitlines()]
    assert [row["status"] for row in rows] == ["ok", "error"]
    assert rows[1]["error"]


def test_agent_cli_appends_trace(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    model = FakeModel(proposal())
    destination = tmp_path / "attempts.jsonl"
    original = (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8")

    with patch("counterfact.model.ProviderModel", return_value=model):
        code = main([
            "agent", "--repo", str(EXAMPLE), "--issue", "Keep discounts subtractive.",
            "--provider", "openai", "--model", "test-model", "--trace", str(destination),
        ])

    printed = json.loads(capsys.readouterr().out)
    saved = json.loads(destination.read_text(encoding="utf-8"))
    assert code == 0
    assert printed == saved
    assert saved["decision"] == "verification_required"
    assert (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8") == original


@pytest.mark.parametrize(("path", "old_text", "error"), [
    ("shop/pricing.py", "return subtotal - discount", None),
    ("shop/pricing.py", "t", "match exactly once"),
    ("shop/pricing.py", "not present", "match exactly once"),
    ("../pricing.py", "return subtotal - discount", "inspected Python file"),
])
def test_structured_agent_builds_or_rejects_a_diff(path, old_text, error, tmp_path, capsys):
    class EditModel(FakeModel):
        def generate(self, instructions, prompt, schema, **kwargs):
            if schema == FORECAST_SCHEMA:
                return super().generate(instructions, prompt, schema, **kwargs)
            assert "edits" in schema["properties"]
            return ModelReply(json.dumps({"edits": [{
                "path": path, "old_text": old_text, "new_text": "return (subtotal - discount)",
            }]}), "resolved-model", {})

    destination = tmp_path / "attempt.jsonl"
    pricing = EXAMPLE / "shop" / "pricing.py"
    original = pricing.read_bytes()
    with patch("counterfact.model.ProviderModel", return_value=EditModel(proposal())):
        status = main([
            "agent", "--repo", str(EXAMPLE), "--issue", "Keep discounts subtractive.",
            "--model", "test-model", "--trace", str(destination), "--structured-edits", "--run-tests",
        ])
    trace = json.loads(capsys.readouterr().out)
    assert json.loads(destination.read_text(encoding="utf-8")) == trace
    if error:
        assert status == 1
        assert error in trace["error"]
        assert trace["patch"] is None
    else:
        assert status == 0
        assert trace["patch"].startswith("--- a/shop/pricing.py\n+++ b/shop/pricing.py\n")
        assert trace["decision"] == "candidate_passed"
    assert pricing.read_bytes() == original


@pytest.mark.parametrize("structured_edits", [False, True])
def test_repair_keeps_forecast_and_failure_evidence(structured_edits) -> None:
    class RepairModel(FakeModel):
        def generate(self, instructions, prompt, schema, **kwargs):
            if schema == PATCH_SCHEMA and len(self.calls) == 2:
                self.proposal["patch"] = PATCH.replace(
                    "+    return subtotal + discount", "+    return (subtotal - discount)"
                )
            if schema == EDIT_SCHEMA:
                value = "subtotal + discount" if len(self.calls) == 1 else "(subtotal - discount)"
                self.proposal["edits"] = [{
                    "path": "shop/pricing.py",
                    "old_text": "subtotal - discount",
                    "new_text": value,
                }]
            return super().generate(instructions, prompt, schema, **kwargs)

    model = RepairModel(proposal())
    original = (EXAMPLE / "shop/pricing.py").read_bytes()
    trace = run_agent(EXAMPLE, "Keep discounts subtractive", model,
                      run_tests=True, max_attempts=2, structured_edits=structured_edits)
    assert [attempt.decision for attempt in trace.attempts] == ["revise", "candidate_passed"]
    assert len(model.calls) == 3
    first = json.loads(model.calls[1]["prompt"])
    second = json.loads(model.calls[2]["prompt"])
    assert second["forecasts"] == first["forecasts"]
    assert second["repository_source"] == first["repository_source"]
    feedback = second["repair_feedback"]
    assert "test_discounted_total" in feedback
    assert "== 8" in feedback
    assert feedback.index("Test output") < feedback.index("Previous candidate diff")
    assert len(feedback) <= 8000
    assert "expected and actual" in second["repair_instruction"]
    assert "do not repeat" in second["repair_instruction"].lower()
    assert trace.to_dict()["usage"]["total_tokens"] == 90
    assert trace.stop_reason == "candidate_passed"
    assert (EXAMPLE / "shop/pricing.py").read_bytes() == original


@pytest.mark.parametrize("structured_edits", [False, True])
def test_duplicate_repair_retains_cost_without_executing_again(tmp_path: Path, structured_edits) -> None:
    model = FakeModel(proposal(edits=[{
        "path": "shop/pricing.py", "old_text": "subtotal - discount", "new_text": "subtotal + discount",
    }]))
    trace = run_agent(EXAMPLE, "Keep discounts subtractive", model,
                      run_tests=True, max_attempts=2, structured_edits=structured_edits)
    assert len(model.calls) == 3
    assert trace.stop_reason == "duplicate_candidate"
    assert trace.decision == "revise"
    assert len(trace.attempts) == 2
    first, repair = trace.attempts
    assert first.validation["executed"]
    assert repair.patch == first.patch
    assert repair.validation is None
    assert repair.usage["total_tokens"] == 30
    destination = tmp_path / "loops.jsonl"
    append_trace(destination, trace)
    append_trace(destination, trace)
    assert len(destination.read_text().splitlines()) == 2


@pytest.mark.parametrize("return_code", [None, 2, 3, 4, 5])
def test_uncertain_validation_never_triggers_repair(return_code) -> None:
    from counterfact.validation.runner import ValidationResult

    model = FakeModel(proposal())
    result = ValidationResult(True, ["test"], return_code, [], [], [], "", "uncertain")
    with patch("counterfact.agent.validate_selected", return_value=result):
        trace = run_agent(EXAMPLE, "Keep behavior", model, run_tests=True, max_attempts=2)
    assert trace.decision == "verification_required"
    assert len(model.calls) == 2


def test_repair_requires_execution_before_model_calls() -> None:
    model = FakeModel(proposal())
    with pytest.raises(ValueError, match="run_tests"):
        run_agent(EXAMPLE, "Keep behavior", model, max_attempts=2)
    assert model.calls == []


def test_repair_executes_prior_failures_when_new_graph_drops_them() -> None:
    from counterfact.impact.predictor import predict_impact

    calls = 0

    class DistinctRepair(FakeModel):
        def generate(self, instructions, prompt, schema, **kwargs):
            if len(self.calls) == 2:
                self.proposal["patch"] = PATCH.replace(
                    "+    return subtotal + discount", "+    return (subtotal + discount)"
                )
            return super().generate(instructions, prompt, schema, **kwargs)

    def drop_second_selection(graph, diff):
        nonlocal calls
        impact = predict_impact(graph, diff)
        calls += 1
        if calls == 2:
            impact.candidate_tests.clear()
        return impact

    with patch("counterfact.agent.predict_impact", side_effect=drop_second_selection):
        trace = run_agent(EXAMPLE, "Keep behavior", DistinctRepair(proposal()),
                          run_tests=True, max_attempts=2)
    assert trace.attempts[1].validation["executed"]
    assert trace.attempts[1].validation["selected_tests"] == trace.attempts[0].validation["observed_failures"]
    assert trace.decision == "revise"
    assert trace.stop_reason == "attempt_limit"


def test_repair_retains_malformed_second_reply() -> None:
    class BrokenRepair(FakeModel):
        def generate(self, instructions, prompt, schema, **kwargs):
            if len(self.calls) == 2:
                self.proposal["patch"] = "invalid patch"
            return super().generate(instructions, prompt, schema, **kwargs)

    model = BrokenRepair(proposal())
    trace = run_agent(EXAMPLE, "Keep behavior", model, run_tests=True, max_attempts=2)
    assert trace.attempts[0].decision == "revise"
    assert trace.attempts[1].status == "error"
    assert trace.stop_reason == "error"
    assert len(model.calls) == 3


def test_loop_cli_writes_aggregate_trace(tmp_path, capsys) -> None:
    destination = tmp_path / "loop.jsonl"
    model = FakeModel(proposal())
    with patch("counterfact.model.ProviderModel", return_value=model):
        code = main([
            "agent", "--repo", str(EXAMPLE), "--issue", "Keep behavior",
            "--model", "fake", "--trace", str(destination),
            "--max-attempts", "2", "--run-tests",
        ])
    saved = json.loads(destination.read_text())
    assert json.loads(capsys.readouterr().out) == saved
    assert code == 1
    assert len(saved["attempts"]) == 2
    assert saved["stop_reason"] == "duplicate_candidate"
    assert saved["usage"]["total_tokens"] == 90
