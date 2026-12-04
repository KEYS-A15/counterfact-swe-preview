from __future__ import annotations

import json
import io
import subprocess
import sys
import tomllib
import warnings
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from counterfact.benchmark.manifest import BenchmarkCase, BenchmarkManifest, load_manifest
from counterfact.benchmark.runner import (
    ANSI_RE, FAILURE_RE, TEST_NODE_RE, _policy_metrics, _run, _runtime_metrics, _scoped_tests,
    _testmon_command, run_benchmark,
)
from counterfact.cli import _BenchmarkProgress, _render_benchmark, _render_summary
from counterfact.impact.predictor import predict_impact


PROJECT = Path(__file__).resolve().parents[1]
PILOT = PROJECT / "benchmarks" / "pilot.toml"


def test_pilot_benchmark_measures_failure_recall_and_reduction() -> None:
    manifest = load_manifest(PILOT)
    assert manifest.version == 1
    assert manifest.cases[0].repository == (PROJECT / "examples" / "sample_repo").resolve()

    result = run_benchmark(manifest)[0]
    assert result.status == "ok"
    assert result.metrics.total_tests == 4
    assert result.metrics.selected_tests == 3
    assert result.metrics.test_reduction == 0.25
    assert result.metrics.full_suite_failures == 3
    assert result.metrics.failure_recall == 1.0
    assert result.metrics.failure_precision == 1.0
    assert result.metrics.safe_failure_selection is True
    assert result.metrics.missed_failures == []
    assert result.baselines["changed_test_files"]["failure_recall"] == 0.0


def test_benchmark_uses_requested_predictor() -> None:
    seeds = []

    def fake_llm(graph, diff, diff_text, model, provider, include_baseline, seed, temperature):
        seeds.append(seed)
        report = predict_impact(graph, diff)
        report.predictor = "hybrid" if include_baseline else "llm"
        report.provider = provider
        report.model = model
        report.recommended_action = "run_full_suite"
        return report

    with patch("counterfact.benchmark.runner.predict_impact_llm", side_effect=fake_llm):
        results = run_benchmark(load_manifest(PILOT), "hybrid", "ollama", "test-model", trials=2, seed=7)
        result = results[0]

    assert [item.trial for item in results] == [1, 2]
    assert [item.execution_seed for item in results] == [7, 8]
    assert seeds == [7, 8]
    assert result.impact_report["predictor"] == "hybrid"
    assert result.impact_report["provider"] == "ollama"
    assert result.impact_report["model"] == "test-model"
    assert result.metrics.selected_tests == 3
    assert result.metrics.policy_selected_tests == 4
    assert result.metrics.policy_test_reduction == 0.0
    assert result.metrics.policy_failure_recall == 1.0
    assert "policy reduction 0.000+/-0.000" in _render_benchmark(results, Path("results.jsonl"))


def test_benchmark_reports_each_case_before_it_starts() -> None:
    started = []

    run_benchmark(load_manifest(PILOT), on_case_start=lambda case, trial: started.append((case.id, trial)))

    assert started == [("synthetic-discount-regression", 1)]


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_benchmark_progress_redraws_one_line_and_resumes() -> None:
    stream = _TTY()
    progress = _BenchmarkProgress(3, 2, completed=1, errors=1, stream=stream)
    case = load_manifest(PILOT).cases[0]

    progress.case_started(case, 2)
    progress.result_finished(Mock(status="error"))

    output = stream.getvalue()
    assert output.startswith("\r")
    assert "66.7% 2/3" in output
    assert "T2/2 E2" in output
    assert case.id in output
    assert "\n" not in output


def test_benchmark_progress_is_silent_without_a_tty() -> None:
    stream = io.StringIO()
    progress = _BenchmarkProgress(3, 1, stream=stream)

    progress.case_started(load_manifest(PILOT).cases[0], 1)

    assert stream.getvalue() == ""


def test_benchmark_progress_keeps_warnings_off_the_live_line() -> None:
    stream = _TTY()
    previous_showwarning = warnings.showwarning

    with _BenchmarkProgress(1, 1, stream=stream):
        warnings.warn_explicit("invalid escape sequence", SyntaxWarning, "legacy.py", 7)

    output = stream.getvalue()
    warning = "legacy.py:7: SyntaxWarning: invalid escape sequence"
    assert output.count(warning) == 1
    assert warning + "\n\r[" in output
    assert warnings.showwarning is previous_showwarning


@pytest.mark.parametrize(
    ("action", "predictor", "analysis", "selected", "full", "expected"),
    [
        ("run_selected_tests", "static", 2.0, 3.0, 10.0, (5.0, 0.5, 2.0, 0.5)),
        ("run_full_suite", "static", 2.0, 3.0, 10.0, (12.0, -0.2, 0.833333, 1.2)),
        ("run_full_suite", "guided-static", 2.0, 3.0, 10.0, (15.0, -0.5, 0.666667, 1.5)),
    ],
)
def test_policy_runtime_accounts_for_execution_and_overhead(
    action: str, predictor: str, analysis: float, selected: float, full: float,
    expected: tuple[float, float, float, float],
) -> None:
    assert _runtime_metrics(action, predictor, analysis, selected, full) == expected


def test_benchmark_cli_writes_jsonl(tmp_path: Path) -> None:
    output = tmp_path / "pilot.jsonl"
    process = subprocess.run(
        [sys.executable, "-m", "counterfact.cli", "benchmark", "--manifest", str(PILOT), "--output", str(output)],
        cwd=PROJECT, text=True, capture_output=True, check=True,
    )
    assert "synthetic-discount-regression: ok" in process.stdout
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["schema_version"] == 2
    assert rows[0]["metrics"]["failure_recall"] == 1.0
    resumed = subprocess.run(
        [sys.executable, "-m", "counterfact.cli", "benchmark", "--manifest", str(PILOT),
         "--output", str(output), "--resume"],
        cwd=PROJECT, text=True, capture_output=True, check=True,
    )
    assert "All 1 result row(s) are already complete" in resumed.stdout
    assert len(output.read_text(encoding="utf-8").splitlines()) == 1

    row = json.loads(output.read_text(encoding="utf-8"))
    row["schema_version"] = 1
    output.write_text(json.dumps(row) + "\n", encoding="utf-8")
    incompatible = subprocess.run(
        [sys.executable, "-m", "counterfact.cli", "benchmark", "--manifest", str(PILOT),
         "--output", str(output), "--resume"],
        cwd=PROJECT, text=True, capture_output=True, check=False,
    )
    assert incompatible.returncode == 2
    assert "existing output does not match" in incompatible.stderr


def test_result_summary_reports_policy_aggregates(tmp_path: Path) -> None:
    output = tmp_path / "results.jsonl"
    rows = [
        {
            "case_id": "a", "trial": 1, "status": "ok",
            "impact_report": {
                "predictor": "testmon-static", "recommended_action": "run_selected_tests",
                "candidate_tests": [
                    {"nodeid": "tests/test_a.py::test_a", "selection": "testmon"},
                    {"nodeid": "tests/test_b.py::test_b", "selection": "static"},
                ],
            },
            "metrics": {"total_tests": 100, "policy_selected_tests": 20,
                        "full_suite_failures": 2, "policy_failure_recall": 0.5,
                        "policy_test_reduction": 0.8, "policy_safe_failure_selection": False},
        },
        {
            "case_id": "b", "trial": 1, "status": "error",
            "impact_report": {
                "predictor": "testmon-static", "recommended_action": "run_full_suite",
                "candidate_tests": [
                    {"nodeid": "tests/test_c.py::test_c", "selection": "module_fallback"},
                ],
            },
            "metrics": {"total_tests": 50, "policy_selected_tests": 50,
                        "full_suite_failures": 1, "policy_failure_recall": 1.0,
                        "policy_test_reduction": 0.0, "policy_safe_failure_selection": True},
        },
    ]
    output.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    summary = _render_summary([output])

    assert "errors 1 | full-suite fallbacks 1 | safe 1/2" in summary
    assert "macro recall 0.750 | micro recall 0.667" in summary
    assert "macro reduction 0.400 | micro reduction 0.533 | selected 70/150" in summary
    assert "mean policy time n/a s | runtime reduction n/a | speedup n/a" in summary
    assert "mean analysis time n/a s | selected suite n/a s | full suite n/a s" in summary
    assert "selection sources module fallback 1 | static 1 | testmon 1" in summary

    for row, policy_time, runtime_reduction, speedup in zip(rows, (5.0, 12.0), (0.5, -0.2), (2.0, 0.833333)):
        row["metrics"].update(policy_seconds=policy_time, policy_runtime_reduction=runtime_reduction,
                              policy_speedup=speedup, analysis_seconds=2.0,
                              selected_suite_seconds=3.0, full_suite_seconds=10.0)
    trial_two = [{**row, "trial": 2, "metrics": dict(row["metrics"])} for row in rows]
    trial_two[0]["metrics"]["policy_seconds"] = 7.0
    trial_two[1]["metrics"]["policy_seconds"] = 14.0
    output.write_text("".join(json.dumps(row) + "\n" for row in [*rows, *trial_two]), encoding="utf-8")
    repeated = _render_summary([output])
    assert "macro recall 0.750+/-0.000" in repeated
    assert "mean policy time 9.500+/-1.000 s" in repeated
    assert "mean analysis time 2.000+/-0.000 s | selected suite 3.000+/-0.000 s " \
           "| full suite 10.000+/-0.000 s" in repeated


def test_manifest_rejects_duplicate_case_ids(tmp_path: Path) -> None:
    repository = (PROJECT / "examples" / "sample_repo").as_posix()
    diff = (PROJECT / "examples" / "discount-regression.patch").as_posix()
    manifest = tmp_path / "invalid.toml"
    manifest.write_text(
        f'''version = 1
[[cases]]
id = "same"
repository = "{repository}"
diff = "{diff}"
test_command = ["pytest"]
[[cases]]
id = "same"
repository = "{repository}"
diff = "{diff}"
test_command = ["pytest"]
''',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Duplicate benchmark case id"):
        load_manifest(manifest)


def test_collection_parser_accepts_spaces_in_parameter_ids() -> None:
    output = "tests/test_values.py::test_value[a b]\n1 test collected"
    assert TEST_NODE_RE.findall(output) == ["tests/test_values.py::test_value[a b]"]


def test_failure_parser_accepts_colored_pytest_output() -> None:
    output = "\x1b[31mFAILED\x1b[0m tests/test_value.py::test_value - AssertionError"
    assert FAILURE_RE.findall(ANSI_RE.sub("", output)) == ["tests/test_value.py::test_value"]


def test_benchmark_command_imports_src_layout(tmp_path: Path) -> None:
    package = tmp_path / "src" / "example_package"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VALUE = 7\n", encoding="utf-8")

    result = _run((sys.executable, "-c", "import example_package; assert example_package.VALUE == 7"), tmp_path, 5)

    assert result.return_code == 0


def test_full_suite_policy_has_full_recall_even_when_collection_misses_failure() -> None:
    count, reduction, recall, safe = _policy_metrics(
        "run_full_suite", 10, {"tests/test_seen.py::test_seen"}, set(),
        {"tests/test_unseen.py::test_unseen"}, True,
    )

    assert (count, reduction, recall, safe) == (10, 0.0, 1.0, True)


def test_selected_policy_matches_parameterized_failures_observed_by_pytest() -> None:
    failure = "tests/test_values.py::test_value[zero]"
    count, reduction, recall, safe = _policy_metrics(
        "run_selected_tests", 10, {"tests/test_values.py::test_value"}, {failure}, {failure}, True,
    )

    assert (count, reduction, recall, safe) == (1, 0.9, 1.0, True)


def test_guided_hybrid_uses_observed_failures_as_interpreter_evidence() -> None:
    def fake_llm(graph, diff, diff_text, model, provider, include_baseline, seed, temperature):
        report = predict_impact(graph, diff)
        report.provider = provider
        report.model = model
        report.recommended_action = "run_full_suite"
        return report

    with patch("counterfact.benchmark.runner.predict_impact_llm", side_effect=fake_llm):
        result = run_benchmark(load_manifest(PILOT), "guided-hybrid", "ollama", "test-model")[0]

    assert result.impact_report["predictor"] == "guided-hybrid"
    assert result.impact_report["recommended_action"] == "run_selected_tests"
    assert result.metrics.policy_failure_recall == 1.0
    assert "Python probe observed 3 failure(s)" in result.diagnostics[-1]


def test_guided_static_repeats_without_calling_an_llm() -> None:
    with patch("counterfact.benchmark.runner.predict_impact_llm", side_effect=AssertionError("LLM called")):
        results = run_benchmark(load_manifest(PILOT), "guided-static", trials=2)

    assert [result.trial for result in results] == [1, 2]
    assert all(result.impact_report["predictor"] == "guided-static" for result in results)
    assert all(result.impact_report["recommended_action"] == "run_selected_tests" for result in results)
    assert all(result.impact_report["usage"] == {} for result in results)


def test_differential_static_keeps_only_tests_that_enter_changed_functions(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "pricing.py").write_text(
        "def discounted_total(subtotal, discount):\n"
        "    return subtotal - discount\n",
        encoding="utf-8",
    )
    (repository / "test_pricing.py").write_text(
        "from pricing import discounted_total\n\n"
        "def test_discounted_total():\n"
        "    assert discounted_total(10, 2) == 8\n\n"
        "def test_import_only():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    diff = tmp_path / "change.patch"
    diff.write_text(
        "--- a/pricing.py\n"
        "+++ b/pricing.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def discounted_total(subtotal, discount):\n"
        "-    return subtotal - discount\n"
        "+    return subtotal + discount\n",
        encoding="utf-8",
    )
    case = BenchmarkCase(
        "differential", repository, diff,
        (sys.executable, "-m", "pytest", "-q", "test_pricing.py"),
        (sys.executable, "-m", "pytest", "--collect-only", "-q", "test_pricing.py"),
        (), 30,
    )

    result = run_benchmark(BenchmarkManifest(tmp_path / "manifest.toml", 1, (case,)), "differential-static")[0]

    assert result.status == "ok"
    assert result.schema_version == 2
    assert result.probe_run and result.probe_run.return_code == 0
    assert result.metrics.selected_tests == 1
    assert result.selected_run.collected_tests == ["test_pricing.py::test_discounted_total"]
    assert result.metrics.failure_recall == 1.0
    assert result.impact_report["candidate_tests"] == [{
        "nodeid": "test_pricing.py::test_discounted_total",
        "reason": "clean trace entered 1 changed function(s)",
        "distance": None,
        "selection": "differential_trace",
        "trace_symbols": ["pricing:discounted_total"],
    }]
    assert "traced 1/2 static candidate test(s)" in result.diagnostics[0]


def test_differential_static_falls_back_when_clean_code_has_no_traceable_function(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "settings.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repository / "test_settings.py").write_text(
        "from settings import VALUE\n\n"
        "def test_value():\n"
        "    assert VALUE == 1\n",
        encoding="utf-8",
    )
    diff = tmp_path / "change.patch"
    diff.write_text(
        "--- a/settings.py\n"
        "+++ b/settings.py\n"
        "@@ -1 +1 @@\n"
        "-VALUE = 1\n"
        "+VALUE = 2\n",
        encoding="utf-8",
    )
    case = BenchmarkCase(
        "module-change", repository, diff,
        (sys.executable, "-m", "pytest", "-q"),
        (sys.executable, "-m", "pytest", "--collect-only", "-q"),
        (), 30,
    )

    result = run_benchmark(BenchmarkManifest(tmp_path / "manifest.toml", 1, (case,)), "differential-static")[0]

    assert result.status == "ok"
    assert result.impact_report["recommended_action"] == "run_full_suite"
    assert result.metrics.policy_safe_failure_selection is True
    assert result.metrics.policy_selected_tests == result.metrics.total_tests


def test_differential_static_traces_decorated_functions(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    (repository / "pricing.py").write_text(
        "class Pricing:\n"
        "    @staticmethod\n"
        "    def total(value):\n"
        "        return value\n",
        encoding="utf-8",
    )
    (repository / "test_pricing.py").write_text(
        "from pricing import Pricing\n\n"
        "def test_total():\n"
        "    assert Pricing.total(2) == 2\n",
        encoding="utf-8",
    )
    diff = tmp_path / "change.patch"
    diff.write_text(
        "--- a/pricing.py\n"
        "+++ b/pricing.py\n"
        "@@ -2,3 +2,3 @@\n"
        "     @staticmethod\n"
        "     def total(value):\n"
        "-        return value\n"
        "+        return value + 1\n",
        encoding="utf-8",
    )
    case = BenchmarkCase(
        "decorated", repository, diff,
        (sys.executable, "-m", "pytest", "-q"),
        (sys.executable, "-m", "pytest", "--collect-only", "-q"),
        (), 30,
    )

    result = run_benchmark(BenchmarkManifest(tmp_path / "manifest.toml", 1, (case,)), "differential-static")[0]

    assert result.metrics.selected_tests == 1
    assert result.metrics.failure_recall == 1.0
    assert result.impact_report["candidate_tests"][0]["trace_symbols"] == ["pricing:Pricing.total"]


def test_testmon_learns_on_clean_revision_then_selects_for_patch() -> None:
    result = run_benchmark(load_manifest(PILOT), "testmon")[0]

    assert result.status == "ok"
    assert result.impact_report["predictor"] == "testmon"
    assert result.metrics.selected_tests == 3
    assert result.metrics.failure_recall == 1.0
    assert "--testmon" in result.selected_run.command
    assert "pytest-testmon clean run" in result.diagnostics[0]


def test_testmon_static_runs_static_candidates_missing_from_dynamic_selection() -> None:
    real_run = _run

    def hide_two_dynamic_tests(command, repository, timeout, seed=None):
        result = real_run(command, repository, timeout, seed)
        if "--testmon-nocollect" in command:
            result.collected_tests = result.collected_tests[:1]
            result.failures = result.failures[:1]
        return result

    with patch("counterfact.benchmark.runner._run", side_effect=hide_two_dynamic_tests):
        results = run_benchmark(load_manifest(PILOT), "testmon-static", trials=2)
        result = results[0]

    assert [item.trial for item in results] == [1, 2]
    assert result.status == "ok"
    assert result.metrics.selected_tests == 3
    assert result.metrics.failure_recall == 1.0
    assert "static added 2" in result.diagnostics[0]


def test_testmon_static_recovers_a_valid_empty_plan_with_module_fallback() -> None:
    real_run = _run

    def empty_testmon_selection(command, repository, timeout, seed=None):
        result = real_run(command, repository, timeout, seed)
        if "--testmon-nocollect" in command:
            result.return_code = 5
            result.collected_tests = []
            result.failures = []
        return result

    def empty_static_plan(graph, diff, direct_module_fallback=False):
        report = predict_impact(graph, diff, direct_module_fallback=direct_module_fallback)
        report.candidate_tests = []
        return report

    fallback = ["tests/test_pricing.py::test_discounted_total"]
    with (
        patch("counterfact.benchmark.runner._run", side_effect=empty_testmon_selection),
        patch("counterfact.benchmark.runner.predict_impact", side_effect=empty_static_plan),
        patch("counterfact.benchmark.runner._affected_module_tests", return_value=fallback),
    ):
        result = run_benchmark(load_manifest(PILOT), "testmon-static")[0]

    assert result.metrics.selected_tests == 1
    assert result.selected_run.collected_tests == fallback
    assert result.impact_report["candidate_tests"][0]["selection"] == "module_fallback"
    assert "module fallback 1" in result.diagnostics[0]


def test_testmon_static_does_not_mask_an_invalid_selection_with_fallback() -> None:
    real_run = _run

    def time_out_testmon_selection(command, repository, timeout, seed=None):
        result = real_run(command, repository, timeout, seed)
        if "--testmon-nocollect" in command:
            result.return_code = None
            result.timed_out = True
            result.collected_tests = []
            result.failures = []
        return result

    with (
        patch("counterfact.benchmark.runner._run", side_effect=time_out_testmon_selection),
        patch("counterfact.benchmark.runner._affected_module_tests", side_effect=AssertionError("fallback ran")),
    ):
        result = run_benchmark(load_manifest(PILOT), "testmon-static")[0]

    assert result.impact_report["recommended_action"] == "run_full_suite"
    assert result.metrics.policy_selected_tests == result.metrics.total_tests


def test_benchmark_seed_is_stable_per_test(tmp_path: Path) -> None:
    (tmp_path / "test_random.py").write_text(
        "import random\n"
        "def test_consume(): random.random()\n"
        "def test_target(): print(f'VALUE={random.random()}')\n",
        encoding="utf-8",
    )

    full = _run((sys.executable, "-m", "pytest", "-q", "-s"), tmp_path, 10, seed=7)
    selected = _run(
        (sys.executable, "-m", "pytest", "-q", "-s", "test_random.py::test_target"),
        tmp_path, 10, seed=7,
    )

    value = lambda output: output.split("VALUE=", 1)[1].splitlines()[0]
    assert value(full.output_tail) == value(selected.output_tail)


def test_run_normalizes_volatile_addresses_in_verbose_node_ids(tmp_path: Path) -> None:
    result = _run(
        (sys.executable, "-c", "print('tests/test_value.py::test_value[<X at 0x123ABC>] PASSED [100%]')"),
        tmp_path, 5,
    )

    assert result.collected_tests == ["tests/test_value.py::test_value[<X at 0x...>]"]


def test_history_corpus_contains_100_pinned_cases() -> None:
    root = PROJECT / "benchmarks" / "history-100"
    data = tomllib.loads((root / "all.toml").read_text(encoding="utf-8"))
    ids = [case["id"] for case in data["cases"]]

    assert len(ids) == len(set(ids)) == 100
    assert all((root / case["diff"]).is_file() for case in data["cases"])


def test_testmon_command_keeps_manifest_version() -> None:
    command = ("uv", "run", "--with", "pytest-testmon==1.3.1", "python", "-m", "pytest")

    assert _testmon_command(command).count("pytest-testmon==1.3.1") == 1


def test_old_testmon_omits_unsupported_nocollect_option() -> None:
    command = ("uv", "run", "--with", "pytest-testmon==0.9.19", "python", "-m", "pytest")

    result = _testmon_command(command, "--testmon-nocollect", "-vv")

    assert "--testmon-nocollect" not in result
    assert result[-2:] == ("--testmon", "-vv")


def test_static_additions_stay_within_manifest_test_files() -> None:
    tests = ["tests/test_one.py::test_one", "tests/test_two.py::test_two"]

    assert _scoped_tests(tests, ("pytest", "tests/test_one.py")) == ["tests/test_one.py::test_one"]
    assert _scoped_tests(
        [*tests, "tests/test_one.py::test_other"], ("pytest", "tests/test_one.py::test_one")
    ) == ["tests/test_one.py::test_one"]
