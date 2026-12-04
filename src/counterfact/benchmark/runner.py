"""Execute benchmark cases in isolated filesystem copies."""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from counterfact.diff.analyzer import FilePatch, analyze_diff
from counterfact.graph.builder import build_repository_graph
from counterfact.graph.repository import RepositoryGraph
from counterfact.graph.symbols import is_test_path
from counterfact.graph.tests import pytest_nodeid
from counterfact.impact.llm import predict_impact_llm
from counterfact.impact.predictor import predict_impact
from counterfact.impact.schema import ImpactReport
from counterfact.validation.runner import apply_patches, copy_repository

from .manifest import BenchmarkCase, BenchmarkManifest
from .schema import BenchmarkMetrics, BenchmarkResult, CommandResult


FAILURE_RE = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)
TEST_NODE_RE = re.compile(r"^(\S.*::.*\S)$", re.MULTILINE)
EXECUTED_NODE_RE = re.compile(
    r"^(\S.*::.*\S)\s+(?:PASSED|FAILED|SKIPPED|XFAIL|XPASS|ERROR|SUBPASS|SUBFAIL)(?:\s+\[[^]]+\])?$",
    re.MULTILINE,
)
ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ADDRESS_RE = re.compile(r"0x[0-9a-fA-F]+")
OUTPUT_TAIL_CHARS = 8_000
TESTMON_REQUIREMENT = "pytest-testmon==2.2.0"


def _expand(command: tuple[str, ...], repository: Path) -> list[str]:
    replacements = {"{python}": sys.executable, "{repo}": str(repository)}
    return [replacements.get(part, part.replace("{repo}", str(repository))) for part in command]


def _run(
    command: tuple[str, ...], repository: Path, timeout: int, seed: int | None = None,
    environment: dict[str, str] | None = None, plugins: tuple[str, ...] = (),
) -> CommandResult:
    argv = _expand(command, repository)
    env = os.environ.copy()
    import_roots = [repository / "src", repository] if (repository / "src").is_dir() else [repository]
    if seed is not None:
        env["COUNTERFACT_BENCHMARK_SEED"] = str(seed)
        env["PYTHONHASHSEED"] = str(seed)
        plugins = (*plugins, "_counterfact_seed")
    if plugins:
        import_roots.insert(0, Path(__file__).parent)
        env["PYTEST_PLUGINS"] = ",".join(filter(None, (env.get("PYTEST_PLUGINS"), *plugins)))
    if environment:
        env.update(environment)
    env["PYTHONPATH"] = os.pathsep.join(map(str, import_roots)) + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("SETUPTOOLS_SCM_PRETEND_VERSION", "0.0")
    started = time.perf_counter()
    try:
        process = subprocess.run(argv, cwd=repository, env=env, capture_output=True, text=True,
                                 timeout=timeout, check=False)
        duration = time.perf_counter() - started
        output = process.stdout + process.stderr
        plain_output = ADDRESS_RE.sub("0x...", ANSI_RE.sub("", output))
        failures = sorted(set(FAILURE_RE.findall(plain_output)))
        plain_stdout = ADDRESS_RE.sub("0x...", ANSI_RE.sub("", process.stdout))
        executed = EXECUTED_NODE_RE.findall(plain_stdout)
        collected = sorted(set(executed or TEST_NODE_RE.findall(plain_stdout)))
        return CommandResult(argv, process.returncode, round(duration, 6), False, failures, collected,
                             output[-OUTPUT_TAIL_CHARS:])
    except subprocess.TimeoutExpired as exc:
        duration = time.perf_counter() - started
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        output = stdout + stderr
        return CommandResult(argv, None, round(duration, 6), True, [], [], output[-OUTPUT_TAIL_CHARS:])
    except OSError as exc:
        duration = time.perf_counter() - started
        return CommandResult(argv, None, round(duration, 6), False, [], [], str(exc))


def _testmon_command(command: tuple[str, ...], *options: str) -> tuple[str, ...]:
    command = list(command)
    if command[:2] == ["uv", "run"] and not any(
        part.startswith("pytest-testmon==") for part in command
    ):
        command[2:2] = ["--with", TESTMON_REQUIREMENT]
    if "pytest-testmon==0.9.19" in command:
        options = tuple(option for option in options if option != "--testmon-nocollect")
    return (*command, "--testmon", *options)


def _scoped_tests(tests: list[str], command: tuple[str, ...]) -> list[str]:
    targets = {
        part.replace("\\", "/")
        for part in command if part.split("::", 1)[0].endswith(".py")
    }
    return [
        test for test in tests if not targets or any(
            test == target or test.startswith(f"{target}[")
            if "::" in target else test.split("::", 1)[0].replace("\\", "/") == target
            for target in targets
        )
    ]


def _without_test_targets(command: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        part for part in command
        if part.startswith("-") or not part.split("::", 1)[0].endswith(".py")
    )


def _affected_module_tests(graph: RepositoryGraph, impact: ImpactReport) -> list[str]:
    paths = {
        str(item["path"]) for item in impact.affected_symbols
        if item["kind"] == "module" and is_test_path(str(item["path"]))
    }
    return sorted(pytest_nodeid(symbol) for symbol in graph.symbols.values()
                  if symbol.is_test and symbol.path in paths)


def _prepared_copy(source: Path, patches: list[FilePatch], parent: Path, name: str) -> Path:
    destination = parent / name
    copy_repository(source, destination)
    apply_patches(destination, patches)
    return destination


def _trace_targets(
    graph: RepositoryGraph, changed_symbols: list[dict[str, object]], repository: Path,
) -> dict[str, list[dict[str, object]]]:
    targets: dict[str, list[dict[str, object]]] = {}
    trees: dict[str, ast.AST] = {}
    for changed in changed_symbols:
        symbol = graph.symbols.get(str(changed["id"]))
        if symbol is None or symbol.kind not in {"function", "method"}:
            continue
        path = str((repository / symbol.path).resolve())
        if path not in trees:
            trees[path] = ast.parse(Path(path).read_text(encoding="utf-8"), filename=path)
        node = next(
            (item for item in ast.walk(trees[path])
             if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
             and item.lineno == symbol.start_line),
            None,
        )
        start_line = min(
            (decorator.lineno for decorator in node.decorator_list),
            default=symbol.start_line,
        ) if node else symbol.start_line
        targets.setdefault(path, []).append({
            "id": symbol.id, "start_line": start_line, "end_line": symbol.end_line,
        })
    return targets


def _setup(case: BenchmarkCase, repository: Path) -> tuple[list[CommandResult], bool]:
    results: list[CommandResult] = []
    for command in case.setup_commands:
        result = _run(command, repository, case.timeout_seconds)
        results.append(result)
        if result.timed_out or result.return_code != 0:
            return results, False
    return results, True


def _policy_metrics(
    action: str, total: int, selected: set[str], selected_failures: set[str],
    failures: set[str], full_valid: bool,
) -> tuple[int | None, float | None, float | None, bool | None]:
    if action == "run_full_suite":
        return total, 0.0 if total else None, 1.0 if full_valid and failures else None, full_valid or None
    if action == "run_selected_tests":
        count = len(selected)
        reduction = 1 - count / total if total else None
        recall = len(failures & selected_failures) / len(failures) if full_valid and failures else None
        safe = not (failures - selected_failures) if full_valid else None
        return count, reduction, recall, safe
    return None, None, None, None


def _runtime_metrics(
    action: str, predictor: str, analysis: float, selected: float, full: float,
) -> tuple[float | None, float | None, float | None, float | None]:
    if action == "run_selected_tests":
        execution = selected
    elif action == "run_full_suite":
        execution = full + (selected if predictor in {
            "guided-static", "guided-hybrid", "differential-static", "testmon", "testmon-static",
        } else 0.0)
    else:
        return None, None, None, None
    policy = analysis + execution
    ratio = policy / full if full else None
    return (round(policy, 6), round(1 - ratio, 6) if ratio is not None else None,
            round(1 / ratio, 6) if ratio else None, round(ratio, 6) if ratio is not None else None)


def _source_tree(case: BenchmarkCase, parent: Path) -> tuple[Path, list[str]]:
    source = parent / "source"
    if case.revision is None:
        copy_repository(case.repository, source)
        return source, []
    archive = parent / "source.tar"
    result = subprocess.run(
        ["git", "-C", str(case.repository), "archive", "--format=tar", f"--output={archive}", case.revision],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "unknown git archive error"
        raise ValueError(f"Case {case.id!r} cannot read revision {case.revision}: {detail}")
    shutil.unpack_archive(archive, source)
    return source, [f"Prepared repository revision {case.revision}."]


def run_case(
    case: BenchmarkCase, predictor: str = "static", provider: str = "openai", model: str | None = None,
    trial: int = 1, seed: int = 0, temperature: float = 0.0,
) -> BenchmarkResult:
    with tempfile.TemporaryDirectory(prefix=f"counterfact-benchmark-{case.id}-") as temporary:
        root = Path(temporary)
        source, diagnostics = _source_tree(case, root)
        started = time.perf_counter()
        graph = build_repository_graph(source)
        diff_text = case.diff.read_text(encoding="utf-8")
        diff = analyze_diff(graph, diff_text)
        if predictor not in {
            "static", "guided-static", "differential-static", "testmon", "testmon-static",
            "llm", "hybrid", "guided-hybrid",
        }:
            raise ValueError(f"Unknown predictor: {predictor}")
        if predictor in {"static", "guided-static", "differential-static", "testmon-static"}:
            impact = predict_impact(graph, diff, direct_module_fallback=predictor == "testmon-static")
            if predictor in {"differential-static", "testmon-static"}:
                impact.predictor = predictor
                impact.recommended_action = "run_selected_tests"
        elif predictor == "testmon":
            impact = ImpactReport(
                changed_symbols=[symbol.to_dict() for symbol in diff.changed_symbols], affected_symbols=[],
                candidate_tests=[], risk_score=0.0, uncertainty=0.0,
                explanations=["pytest-testmon learned per-test dependencies on the clean revision."],
                changed_files=diff.changed_files, recommended_action="run_selected_tests", predictor="testmon",
            )
        elif not model:
            raise ValueError("model is required with an LLM predictor")
        else:
            impact = predict_impact_llm(
                graph, diff, diff_text, model, provider, predictor in {"hybrid", "guided-hybrid"}, seed, temperature
            )
        analysis_seconds = round(time.perf_counter() - started, 6)
        selected = [str(item["nodeid"]) for item in impact.candidate_tests]

        testmon_valid = True
        differential_valid = True
        probe_run: CommandResult | None = None
        selected_run: CommandResult | None = None
        if predictor == "differential-static":
            initial_selected = _scoped_tests(selected, case.test_command)
            trace_repo = root / "trace-base"
            copy_repository(source, trace_repo)
            trace_setup, trace_ready = _setup(case, trace_repo)
            targets = _trace_targets(graph, impact.changed_symbols, trace_repo)
            trace_output = root / "trace-hits.json"
            if trace_ready and initial_selected and targets:
                trace_config = root / "trace-targets.json"
                trace_config.write_text(json.dumps(targets), encoding="utf-8")
                probe_run = _run(
                    (*_without_test_targets(tuple(part for part in case.test_command if part != "-q")),
                     "-vv", *initial_selected),
                    trace_repo, case.timeout_seconds, seed,
                    {
                        "COUNTERFACT_TRACE_CONFIG": str(trace_config),
                        "COUNTERFACT_TRACE_OUTPUT": str(trace_output),
                    },
                    ("_counterfact_trace",),
                )
                differential_valid = probe_run.return_code == 0 and not probe_run.timed_out and trace_output.is_file()
                hits = json.loads(trace_output.read_text(encoding="utf-8")) if differential_valid else {}
            else:
                probe_run = trace_setup[-1] if not trace_ready else CommandResult(
                    [], None, 0.0, False, [], [],
                    "Differential tracing requires static candidates and changed functions from the clean revision.",
                )
                differential_valid = trace_ready
                hits = {}
            analysis_seconds = round(analysis_seconds + probe_run.duration_seconds, 6)
            selected = sorted(hits)
            impact.candidate_tests = [
                {
                    "nodeid": nodeid,
                    "reason": f"clean trace entered {len(symbols)} changed function(s)",
                    "distance": None,
                    "selection": "differential_trace",
                    "trace_symbols": symbols,
                }
                for nodeid, symbols in sorted(hits.items())
            ]
            if not differential_valid or not selected:
                impact.recommended_action = "run_full_suite"
            impact.explanations.append(
                "A clean Python trace retained static candidates that entered changed functions."
            )
            diagnostics.append(
                f"Differential clean probe {probe_run.duration_seconds:.3f}s; "
                f"traced {len(selected)}/{len(initial_selected)} static candidate test(s)."
            )
        if predictor in {"testmon", "testmon-static"}:
            static_selected = _scoped_tests(selected, case.test_command) if predictor == "testmon-static" else []
            testmon_repo = root / "testmon"
            copy_repository(source, testmon_repo)
            testmon_setup, testmon_ready = _setup(case, testmon_repo)
            clean_run = (_run(_testmon_command(case.test_command), testmon_repo, case.timeout_seconds, seed)
                         if testmon_ready else testmon_setup[-1])
            testmon_valid = clean_run.return_code == 0 and not clean_run.timed_out
            analysis_seconds = round(analysis_seconds + clean_run.duration_seconds, 6)
            if testmon_valid:
                apply_patches(testmon_repo, diff.patches)
                selected_run = _run(
                    _testmon_command(tuple(part for part in case.test_command if part != "-q"),
                                     "--testmon-nocollect", "-vv"),
                    testmon_repo, case.timeout_seconds, seed,
                )
                testmon_valid = selected_run.return_code in (0, 1, 5) and not selected_run.timed_out
                dynamic_selected = selected_run.collected_tests
                selected = dynamic_selected
                static_run: CommandResult | None = None
                used_module_fallback = False
                if predictor == "testmon-static" and testmon_valid:
                    if not dynamic_selected and not static_selected:
                        static_selected = _scoped_tests(
                            _affected_module_tests(graph, impact), case.test_command,
                        )
                        used_module_fallback = bool(static_selected)
                    extra_static = [
                        nodeid for nodeid in static_selected
                        if not any(test == nodeid or test.startswith(f"{nodeid}[") for test in dynamic_selected)
                    ]
                    if extra_static:
                        static_repo = _prepared_copy(source, diff.patches, root, "static-extra")
                        static_setup, static_ready = _setup(case, static_repo)
                        static_run = (_run(
                            (*tuple(part for part in case.test_command if part != "-q"), "-vv", *extra_static),
                            static_repo, case.timeout_seconds, seed,
                        ) if static_ready else static_setup[-1])
                        testmon_valid = static_run.return_code in (0, 1) and not static_run.timed_out
                    if testmon_valid and static_run:
                        selected = sorted(set(dynamic_selected) | set(static_run.collected_tests))
                        selected_run = CommandResult(
                            [*selected_run.command, "+", *static_run.command],
                            1 if selected_run.return_code == 1 or static_run.return_code == 1 else 0,
                            round(selected_run.duration_seconds + static_run.duration_seconds, 6), False,
                            sorted(set(selected_run.failures) | set(static_run.failures)), selected,
                            (selected_run.output_tail + "\n--- static additions ---\n" + static_run.output_tail)[-OUTPUT_TAIL_CHARS:],
                        )
                impact.candidate_tests = [
                    {"nodeid": nodeid,
                     "reason": ("pytest-testmon dynamic dependency" if nodeid in dynamic_selected else
                                "manifest-scoped affected module" if used_module_fallback else
                                "static dependency addition"),
                     "distance": None,
                     "selection": ("testmon" if nodeid in dynamic_selected else
                                   "module_fallback" if used_module_fallback else "static")}
                    for nodeid in selected
                ]
                diagnostics.append(
                    f"pytest-testmon clean run {clean_run.duration_seconds:.3f}s; "
                    f"selected run {selected_run.duration_seconds:.3f}s; selected {len(selected)} test(s)"
                    f"{f'; module fallback {len(static_run.collected_tests)}' if static_run and used_module_fallback else ''}"
                    f"{f'; static added {len(static_run.collected_tests)}' if static_run and not used_module_fallback else ''}."
                )
            else:
                diagnostics.append("pytest-testmon could not build its dependency database on the clean revision.")
            if not testmon_valid:
                impact.recommended_action = "run_full_suite"
                if selected_run is None:
                    selected = []
                    impact.candidate_tests = []

        collect_repo = _prepared_copy(source, diff.patches, root, "collect")
        setup_results, setup_ok = _setup(case, collect_repo)
        if not setup_ok:
            diagnostics.append("Collection setup command failed; results are incomplete.")
        collection = _run(case.collect_command, collect_repo, case.timeout_seconds, seed) if setup_ok else setup_results[-1]

        full_repo = _prepared_copy(source, diff.patches, root, "full")
        full_setup, full_ready = _setup(case, full_repo)
        if not full_ready:
            diagnostics.append("Full-suite setup command failed.")
        full = _run(case.test_command, full_repo, case.timeout_seconds, seed) if full_ready else full_setup[-1]

        if predictor not in {"testmon", "testmon-static"}:
            selected_repo = _prepared_copy(source, diff.patches, root, "selected")
            selected_setup, selected_ready = _setup(case, selected_repo)
            if not selected_ready:
                diagnostics.append("Selected-suite setup command failed.")
            selected_command = (*(
                (*_without_test_targets(tuple(part for part in case.test_command if part != "-q")), "-vv")
                if predictor == "differential-static" else case.test_command
            ), *selected)
            if selected_ready and selected:
                selected_run = _run(selected_command, selected_repo, case.timeout_seconds, seed)
            elif selected_ready:
                selected_run = CommandResult(list(selected_command), None, 0.0, False, [], [],
                                             "No tests were selected; command was not executed.")
            else:
                selected_run = selected_setup[-1]
            if predictor == "differential-static":
                patched_valid = selected_run.return_code in (0, 1) and not selected_run.timed_out
                if selected and not patched_valid:
                    impact.recommended_action = "run_full_suite"
                impact.diagnostics.append(
                    f"Differential execution compared {len(probe_run.failures if probe_run else [])} clean "
                    f"failure(s) with {len(selected_run.failures)} patched failure(s); "
                    f"{impact.recommended_action}."
                )
        elif selected_run is None:
            selected_run = CommandResult([], None, 0.0, False, [], [],
                                         "pytest-testmon selection was not executed.")

    collected = set(collection.collected_tests)
    selected_set = set(selected)
    full_failures = set(full.failures)
    selected_failures = set(selected_run.failures)
    confirmed = sorted(full_failures & selected_failures)
    missed = sorted(full_failures - selected_failures)
    total = len(collected)
    selected_count = len(selected_set)
    selected_fraction = selected_count / total if total else None
    test_reduction = 1.0 - selected_fraction if selected_fraction is not None else None
    failure_recall = len(confirmed) / len(full_failures) if full_failures else None
    failure_precision = len(selected_failures) / selected_count if selected_count else None
    safe = not missed if full.return_code in (0, 1) and not full.timed_out else None
    time_ratio = selected_run.duration_seconds / full.duration_seconds if full.duration_seconds else None
    full_valid = full.return_code in (0, 1) and not full.timed_out
    if predictor in {"guided-static", "guided-hybrid"}:
        impact.predictor = predictor
        probe_valid = selected_run.return_code in (0, 1) and not selected_run.timed_out
        impact.recommended_action = ("run_selected_tests" if probe_valid and selected_failures
                                     else "run_full_suite")
        impact.diagnostics.append(
            f"Python probe observed {len(selected_failures)} failure(s); {impact.recommended_action}."
        )
    policy_count, policy_reduction, policy_recall, policy_safe = _policy_metrics(
        impact.recommended_action, total, selected_set, selected_failures, full_failures, full_valid,
    )
    policy_seconds, runtime_reduction, speedup, policy_time_ratio = _runtime_metrics(
        impact.recommended_action, predictor, analysis_seconds,
        selected_run.duration_seconds, full.duration_seconds,
    )
    metrics = BenchmarkMetrics(
        total_tests=total,
        selected_tests=selected_count,
        selected_fraction=round(selected_fraction, 6) if selected_fraction is not None else None,
        test_reduction=round(test_reduction, 6) if test_reduction is not None else None,
        full_suite_failures=len(full_failures),
        selected_failures=len(selected_failures),
        confirmed_failures=confirmed,
        missed_failures=missed,
        failure_recall=round(failure_recall, 6) if failure_recall is not None else None,
        failure_precision=round(failure_precision, 6) if failure_precision is not None else None,
        safe_failure_selection=safe,
        unknown_selected_tests=sorted(selected_set - collected),
        analysis_seconds=analysis_seconds,
        collection_seconds=collection.duration_seconds,
        selected_suite_seconds=selected_run.duration_seconds,
        full_suite_seconds=full.duration_seconds,
        selected_to_full_time_ratio=round(time_ratio, 6) if time_ratio is not None else None,
        policy_selected_tests=policy_count,
        policy_test_reduction=round(policy_reduction, 6) if policy_reduction is not None else None,
        policy_failure_recall=round(policy_recall, 6) if policy_recall is not None else None,
        policy_safe_failure_selection=policy_safe,
        policy_to_full_time_ratio=policy_time_ratio,
        policy_seconds=policy_seconds,
        policy_runtime_reduction=runtime_reduction,
        policy_speedup=speedup,
    )
    changed_test_files = {path for path in diff.changed_files if is_test_path(path)}
    changed_file_tests = sorted(test for test in collected if test.split("::", 1)[0].replace("\\", "/") in changed_test_files)
    baselines = {
        "all_tests": {"selected_tests": total, "test_reduction": 0.0, "failure_recall": 1.0 if full_failures else None},
        "changed_test_files": {
            "selected_tests": len(changed_file_tests),
            "test_reduction": round(1 - len(changed_file_tests) / total, 6) if total else None,
            "failure_recall": round(len(full_failures & set(changed_file_tests)) / len(full_failures), 6)
            if full_failures else None,
        },
    }
    selected_valid = ((predictor in {"testmon", "testmon-static"} and testmon_valid) or
                      (bool(selected) and selected_run.return_code in (0, 1)) or
                      (not selected and selected_run.return_code is None)) and not selected_run.timed_out
    valid_runs = (bool(collected) and testmon_valid and differential_valid and collection.return_code == 0 and
                  full.return_code in (0, 1) and selected_valid and
                  not collection.timed_out and not full.timed_out)
    status = "ok" if valid_runs else "error"
    if collection.return_code == 0 and not collected:
        diagnostics.append("Collection returned no tests.")
    diagnostics.extend(impact.diagnostics)
    if metrics.unknown_selected_tests:
        diagnostics.append(f"{len(metrics.unknown_selected_tests)} selected test(s) were absent from collection output.")
    return BenchmarkResult(
        2, case.id, str(case.repository), case.revision, str(case.diff), status,
        impact.to_dict(), selected_run, full, collection, metrics, baselines, probe_run,
        diagnostics, trial, seed,
    )


def run_benchmark(
    manifest: BenchmarkManifest, predictor: str = "static", provider: str = "openai", model: str | None = None,
    trials: int = 1, seed: int = 0, temperature: float = 0.0,
    completed: set[tuple[str, int]] | None = None,
    on_result: Callable[[BenchmarkResult], None] | None = None,
    on_case_start: Callable[[BenchmarkCase, int], None] | None = None,
) -> list[BenchmarkResult]:
    if trials < 1:
        raise ValueError("trials must be at least 1")
    if predictor == "static" and trials > 1:
        raise ValueError("multiple trials require an execution-guided or LLM predictor")
    if seed < 0 or seed + trials - 1 > 4_294_967_295:
        raise ValueError("execution seeds must be between 0 and 4294967295")
    results = []
    completed = completed or set()
    for trial in range(1, trials + 1):
        for case in manifest.cases:
            if (case.id, trial) in completed:
                continue
            if on_case_start:
                on_case_start(case, trial)
            result = run_case(case, predictor, provider, model, trial, seed + trial - 1, temperature)
            results.append(result)
            if on_result:
                on_result(result)
    return results


def write_jsonl(results: list[BenchmarkResult], output: Path, append: bool = False) -> None:
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(json.dumps(result.to_dict(), sort_keys=True) + "\n" for result in results)
    with output.open("a" if append else "w", encoding="utf-8") as handle:
        handle.write(content)
