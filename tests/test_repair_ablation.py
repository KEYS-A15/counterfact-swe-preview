import json

import pytest

from counterfact.agent import EDIT_SCHEMA
from counterfact.model import ModelReply, ProviderModel
from scripts.run_repair_ablation import _resolve_blocks, run_ablation


@pytest.mark.parametrize(("payload", "reason"), [
    ("{", "invalid_json"),
    ({"patch": "diff"}, "invalid_edit_list"),
    ({"edits": []}, "empty_edits"),
    ({"edits": [{"block_id": 1, "new_text": "code"}]}, "invalid_edit_fields"),
    ({"edits": [{"block_id": "private-unknown-id", "new_text": "code"}]}, "unknown_block_id"),
    ({"edits": [{"block_id": "target.py:target", "new_text": "def renamed():\n    return 2"}]},
     "wrong_function_block"),
    ({"edits": [{"block_id": "target.py:target", "new_text": "import math\n\ndef target():\n    return 2"}]},
     "wrong_function_block"),
    ({"edits": [{"block_id": "target.py:target", "new_text": "def target():\n    return )"}]},
     "invalid_replacement_syntax"),
    ({"edits": [{"block_id": "target.py:target", "new_text": "def target():\n    return 2"}] * 2},
     "multiple_edits_per_file"),
])
def test_block_replacement_reports_rejections_without_echoing_the_reply(payload, reason):
    reply = ModelReply(payload if isinstance(payload, str) else json.dumps(payload), "scripted", {"total_tokens": 12})
    resolved = _resolve_blocks(reply, {"target.py:target": ("target.py", "def target():\n    return 1")})
    assert json.loads(resolved.text) == {"edits": []}
    assert resolved.invalid_output_reason == reason
    assert resolved.usage == {"total_tokens": 12}


def test_ablation_isolates_failure_evidence_and_scores_paired_outcomes(tmp_path):
    class Model:
        identity = {"provider": "fixture", "model": "scripted"}
        calls = []

        def generate(self, instructions, prompt, schema, **settings):
            assert schema == EDIT_SCHEMA
            context = json.loads(prompt)
            self.calls.append((instructions, context, settings))
            if "return subtotal - discount" in context["previous_candidate_diff"]:
                bound = 0 if "failure_evidence" in context else 1
                return ModelReply(json.dumps({"edits": [{
                    "path": "shop/pricing.py",
                    "old_text": "return subtotal - discount",
                    "new_text": f"return max(subtotal - discount, {bound})",
                }]}), "scripted", {"total_tokens": 12})
            if "shop/inventory.py" in context["previous_candidate_diff"]:
                old_text = ("return stock >= requested" if "failure_evidence" in context
                            else "def available(stock: int) -> bool:\n    return stock > 0")
                return ModelReply(json.dumps({"edits": [{
                    "path": "shop/inventory.py",
                    "old_text": old_text,
                    "new_text": "def available(stock: int, requested: int = 1) -> bool:\n    return stock >= requested",
                }]}), "scripted", {"total_tokens": 12})
            raise ValueError("Scripted provider error")

    model = Model()
    output = tmp_path / "ablation"
    report = run_ablation(model, output, 2, revision="test-revision")
    assert len(model.calls) == 12
    assert ["failure_evidence" in call[1] for call in model.calls] == [False, True, True, False] * 3
    assert report["first_arm_counts"] == {"basic": 3, "evidence": 3}
    pairs = [json.loads(line) for line in (output / "pairs.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [pair["first_arm"] for pair in pairs] == ["basic", "evidence"] * 3
    for index in range(0, len(model.calls), 2):
        basic, guided = sorted(model.calls[index:index + 2], key=lambda call: "failure_evidence" in call[1])
        assert basic[0] == guided[0]
        assert basic[2] == guided[2] == {"seed": index // 6, "temperature": 0}
        assert basic[1] == {key: value for key, value in guided[1].items() if key != "failure_evidence"}
        assert "tests/test_visible_requirement.py::" in guided[1]["failure_evidence"]
        assert "assert " in guided[1]["failure_evidence"]
        assert "test_over_discount_is_floored_through_all_callers" not in json.dumps(guided[1])
    assert report["paired_outcomes"] == {
        "evidence_only": 2, "basic_only": 0, "both_pass": 0, "neither_pass": 2, "unscored": 2,
    }
    assert report["arms"]["basic"]["duplicate_repairs"] == 4
    assert report["arms"]["evidence"]["repair_tokens"] == 48
    assert report["arms"]["evidence"]["invalid_model_outputs"] == 2


def test_block_repair_resolves_clean_source_and_rejects_unknown_ids(tmp_path):
    class Model:
        identity = {"model": "scripted"}

        def generate(self, instructions, prompt, schema, **settings):
            assert schema["properties"]["edits"]["items"]["required"] == ["block_id", "new_text"]
            assert "old_text" not in instructions
            context = json.loads(prompt)
            block_id = "shop/inventory.py:available"
            assert block_id in context["editable_blocks"]
            if "shop/inventory.py" not in context["previous_candidate_diff"]:
                block_id = "outside.py:unknown"
            reply = {"edits": [{"block_id": block_id, "new_text": (
                "def available(stock: int, requested: int = 1) -> bool:\n"
                "    return 0 < requested <= stock"
            )}]}
            return ModelReply(json.dumps(reply), "scripted", {"total_tokens": 12})

    report = run_ablation(Model(), tmp_path / "ablation", 1, revision="fixture", block_edits=True)
    assert report["repair_edit_format"] == "block-id"
    assert report["paired_outcomes"] == {
        "evidence_only": 0, "basic_only": 0, "both_pass": 1, "neither_pass": 2, "unscored": 0,
    }
    for arm in report["arms"].values():
        assert arm["final_passes"] == 1
        assert arm["invalid_model_outputs"] == 2
        assert arm["repair_tokens"] == 36


def test_targeted_rerun_keeps_order_and_records_empty_reply_diagnostics(tmp_path):
    class Model:
        identity = {"provider": "ollama", "model": "scripted"}
        calls = []

        def generate(self, instructions, prompt, schema, *, seed, temperature):
            context = json.loads(prompt)
            evidence = "failure_evidence" in context
            self.calls.append((seed, evidence))
            assert "shop/inventory.py" in context["previous_candidate_diff"]
            if not evidence:
                return ProviderModel("ollama", "scripted")._normalize({
                    "message": {"content": "", "thinking": "private text"},
                    "done_reason": "stop" if seed == 0 else "length",
                    "prompt_eval_count": 850,
                    "eval_count": 142 if seed == 0 else 2048,
                })
            return ModelReply(json.dumps({"edits": [{
                "block_id": "shop/inventory.py:available",
                "new_text": "def available(stock: int, requested: int = 1) -> bool:\n"
                            "    return 0 < requested <= stock",
            }]}), "scripted", {"total_tokens": 12})

    model = Model()
    output = tmp_path / "ablation"
    report = run_ablation(model, output, 2, revision="fixture", block_edits=True, task="requested-stock")
    assert model.calls == [(0, True), (0, False), (1, False), (1, True)]
    assert report["paired_outcomes"]["evidence_only"] == 1
    assert report["paired_outcomes"]["unscored"] == 1
    assert report["arms"]["basic"]["invalid_model_outputs"] == 1
    assert report["arms"]["basic"]["empty_model_replies"] == 2
    assert report["arms"]["basic"]["repair_tokens"] == 992 + 850 + 2048
    assert report["arms"]["basic"]["unknown_repair_tokens"] == 0
    for seed, reason in enumerate(("stop", "length")):
        trace_text = (output / "basic" / f"requested-stock-{seed}.trace.jsonl").read_text(encoding="utf-8")
        attempt = json.loads(trace_text)["attempts"][-1]
        assert attempt["model_error_details"] == {"done_reason": reason, "has_thinking": True}
        assert attempt["invalid_model_output"] == (reason == "stop")
        assert attempt["truncated"] == (reason == "length")
        assert "private text" not in trace_text
