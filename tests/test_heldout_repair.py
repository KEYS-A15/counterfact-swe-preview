import json

from counterfact.model import ModelReply
from scripts import run_heldout_repair
from scripts.run_repair_pilot import RepairCase


def test_manifest_separates_buggy_source_seed_reference_and_tests(tmp_path, monkeypatch):
    calls = []

    def read_revision(repo, revision, path):
        calls.append((revision, path))
        result = 0 if revision.endswith("^") else 2
        return f'def example():\n    """Original docs."""\n    return {result}\n'

    monkeypatch.setattr(run_heldout_repair, "_upstream", read_revision)
    pin = "a" * 40
    cases, references = run_heldout_repair._prepare({"cases": [{
        "id": "historical-example", "fix": pin, "repository": ".", "path": "original.py", "function": "example",
        "issue": "Return the right value.", "seed_from": "return 0", "seed_to": "return 1",
        "visible": "visible test source", "oracle": "independent test source",
    }]}, tmp_path, tmp_path / "materialized")

    assert calls == [(pin + "^", "original.py"), (pin, "original.py")]
    case = cases["historical-example"]
    assert sorted(path.name for path in case.source.iterdir()) == ["target.py"]
    assert (case.source / "target.py").read_text() == "def example():\n    return 0\n"
    assert case.seed_edit["new_text"] == "def example():\n    return 1"
    assert references[case.issue]["edits"][0]["new_text"] == "def example():\n    return 2"
    assert case.visible.read_text() == "visible test source"
    assert case.oracle.read_text() == "independent test source"


def test_model_first_pairs_only_visible_failures_and_reuses_the_exact_patch(tmp_path):
    source = tmp_path / "repo"
    source.mkdir()
    (source / "target.py").write_text("def value():\n    return 0\n")
    visible = tmp_path / "visible.py"
    visible.write_text("from target import value\n\ndef test_visible():\n    assert value() > 1\n")
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text("from target import value\n\ndef test_private_requirement():\n    assert value() == 3\n")
    cases = {name: RepairCase(source, name, visible, oracle)
             for name in ("missed-visible", "passed-visible", "invalid-block")}

    class Model:
        identity = {"model": "scripted"}
        calls = []

        def generate(self, instructions, prompt, schema, **settings):
            context = json.loads(prompt)
            assert "test_private_requirement" not in prompt
            self.calls.append(context)
            if context["issue"] == "invalid-block":
                return ModelReply('{"edits":[{"block_id":"private-unknown-id","new_text":"private output"}]}',
                                  "scripted", {"total_tokens": 13})
            if "previous_candidate_diff" in context:
                value = 3 if "failure_evidence" in context else 1
            else:
                value = 1 if context["issue"] == "missed-visible" else 2
            return ModelReply(json.dumps({"edits": [{
                "block_id": "target.py:value", "new_text": f"def value():\n    return {value}",
            }]}), "scripted", {"total_tokens": 12})

    model = Model()
    output = tmp_path / "out"
    report = run_heldout_repair.run_model_first(model, output, 1, revision="test", cases=cases)
    assert len(model.calls) == 5
    assert report["initial_outcomes"]["eligible"] == 1
    assert report["initial_outcomes"]["visible_pass"] == 1
    assert report["paired_outcomes"]["evidence_only"] == 1
    assert report["evidence"]["gains"] == 1
    assert report["initial_oracle_passes"] == 0
    assert report["visible_pass_oracle_fail"] == 1
    assert report["initial_outcomes"]["invalid_candidate"] == 1
    assert report["initial_invalid_reasons"] == {"unknown_block_id": 1}
    assert report["initial_tokens"] == 37
    score = [json.loads(line) for line in (output / "initial/scores.jsonl").read_text().splitlines()][-1]
    assert score["invalid_output_reason"] == "unknown_block_id"
    trace = (output / "initial/invalid-block-0.trace.jsonl").read_text()
    attempt = json.loads(trace)["attempts"][0]
    assert attempt["invalid_output_reason"] == "unknown_block_id"
    assert "private-unknown-id" not in trace and "private output" not in trace
    initial, basic, evidence, passed, _ = model.calls
    assert "previous_candidate_diff" not in initial and "previous_candidate_diff" not in passed
    assert "+    return 1" in basic["previous_candidate_diff"]
    assert basic == {key: value for key, value in evidence.items() if key != "failure_evidence"}
