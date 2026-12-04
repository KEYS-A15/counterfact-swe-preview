import json

from counterfact.cli import main


def test_replay_scores_saved_candidates_against_the_same_external_tests(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = repo / "pricing.py"
    source.write_text("def price():\n    return 10\n")
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text("from pricing import price\n\ndef test_price():\n    assert price() == 8\n")

    def attempt(value, tokens, start, finish):
        return {
            "patch": f"--- a/pricing.py\n+++ b/pricing.py\n@@ -1,2 +1,2 @@\n def price():\n-    return 10\n+    return {value}\n",
            "decision": "candidate_passed",
            "usage": {"total_tokens": tokens},
            "started_at": f"2026-11-20T00:00:{start:02}+00:00",
            "finished_at": f"2026-11-20T00:00:{finish:02}+00:00",
        }

    fixed, wrong = attempt(8, 40, 0, 3), attempt(12, 40, 0, 3)
    repaired, regressed = attempt(8, 15, 3, 5), attempt(12, 15, 3, 5)
    traces = tmp_path / "traces.jsonl"
    rows = [[wrong, repaired], [fixed, regressed], [fixed], [{"patch": None}]]
    traces.write_text("".join(json.dumps({"schema_version": 1, "attempts": row}) + "\n" for row in rows))

    assert main(["evaluate-repair", str(traces), "--repo", str(repo), "--tests", str(oracle)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["runs"] == 4
    assert report["repairs"] == 2
    assert report["first_passes"] == report["final_passes"] == 2
    assert report["gains"] == report["regressions"] == 1
    assert report["rows"][0]["repair_tokens"] == 15
    assert report["rows"][0]["repair_seconds"] == 2
    assert report["rows"][2]["repair_tokens"] == 0
    assert report["rows"][3]["final"]["status"] == "missing_candidate"
    assert source.read_text() == "def price():\n    return 10\n"


def test_skipped_oracle_check_does_not_count_as_a_pass(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "value.py").write_text("VALUE = 1\n")
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text("import pytest\n\ndef test_value():\n    pytest.skip('unavailable')\n")
    traces = tmp_path / "runs.jsonl"
    traces.write_text(json.dumps({
        "schema_version": 1,
        "attempts": [{"patch": "--- a/value.py\n+++ b/value.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n"}],
    }))
    assert main(["evaluate-repair", str(traces), "--repo", str(repo), "--tests", str(oracle)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["first_passes"] == report["final_passes"] == 0
    assert report["unscored_pairs"] == 1


def test_future_import_from_candidate_is_invalid_before_oracle_collection(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "target.py").write_text("VALUE = 1\n")
    oracle = tmp_path / "test_oracle.py"
    oracle.write_text("from target import VALUE\n\ndef test_value():\n    assert VALUE == 2\n")
    traces = tmp_path / "runs.jsonl"
    traces.write_text(json.dumps({
        "schema_version": 1,
        "attempts": [{"patch": "--- a/target.py\n+++ b/target.py\n@@ -1 +1,2 @@\n VALUE = 1\n"
                               "+from __future__ import annotations\n"}],
    }))
    assert main(["evaluate-repair", str(traces), "--repo", str(repo), "--tests", str(oracle)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rows"][0]["final"]["status"] == "invalid_candidate"
    assert report["unscored_pairs"] == 0
