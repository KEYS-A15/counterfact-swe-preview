"""Command-line entry point."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import threading
import time
import warnings
from collections import Counter
from pathlib import Path
from statistics import mean, pstdev
from typing import TextIO

from counterfact.benchmark.manifest import BenchmarkCase, load_manifest
from counterfact.benchmark.runner import run_benchmark, write_jsonl
from counterfact.benchmark.schema import BenchmarkResult
from counterfact.diff.analyzer import analyze_diff
from counterfact.graph.builder import build_repository_graph
from counterfact.impact.predictor import predict_impact
from counterfact.impact.schema import ImpactReport
from counterfact.validation.runner import ValidationResult, validate_selected


def _clock(seconds: float | None) -> str:
    if seconds is None:
        return "--:--:--"
    seconds = max(0, int(seconds))
    return f"{seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}"


class _BenchmarkProgress:
    def __init__(
        self, total: int, trials: int, completed: int = 0, errors: int = 0,
        stream: TextIO = sys.stderr,
    ) -> None:
        self.total = total
        self.trials = trials
        self.completed = completed
        self.errors = errors
        self.stream = stream
        self.enabled = stream.isatty()
        self.started = time.perf_counter()
        self.initial_completed = completed
        self.case = "preparing"
        self.trial = 1
        self.last_seconds: float | None = None
        self._case_started = self.started
        encoding = getattr(stream, "encoding", None) or "utf-8"
        try:
            "█░".encode(encoding)
            self._filled, self._empty = "█", "░"
        except UnicodeEncodeError:
            self._filled, self._empty = "#", "-"
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._previous_showwarning = warnings.showwarning

    def __enter__(self) -> _BenchmarkProgress:
        if self.enabled:
            self._previous_showwarning = warnings.showwarning
            warnings.showwarning = self._showwarning
            self._draw()
            self._thread = threading.Thread(target=self._refresh, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if not self.enabled:
            return
        self._stop.set()
        if self._thread:
            self._thread.join()
        warnings.showwarning = self._previous_showwarning
        self._draw()
        self.stream.write("\n")
        self.stream.flush()

    def case_started(self, case: BenchmarkCase, trial: int) -> None:
        self.case = case.id
        self.trial = trial
        self._case_started = time.perf_counter()
        self._draw()

    def result_finished(self, result: BenchmarkResult) -> None:
        self.completed += 1
        self.errors += result.status != "ok"
        self.last_seconds = time.perf_counter() - self._case_started
        self._draw()

    def _refresh(self) -> None:
        while not self._stop.wait(0.2):
            self._draw()

    def _draw(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            elapsed = time.perf_counter() - self.started
            new_rows = self.completed - self.initial_completed
            eta = elapsed * (self.total - self.completed) / new_rows if new_rows else None
            percent = self.completed / self.total if self.total else 1.0
            width = shutil.get_terminal_size((120, 20)).columns
            bar_width = 20 if width >= 100 else 10
            filled = round(bar_width * percent)
            bar = self._filled * filled + self._empty * (bar_width - filled)
            visible = max(1, width - 1)
            line = (
                f"[{bar}] {percent:6.1%} {self.completed}/{self.total} "
                f"T{self.trial}/{self.trials} E{self.errors} {_clock(elapsed)} ETA {_clock(eta)}"
            )
            if width >= 110:
                line += f" last {_clock(self.last_seconds)}"
            case_width = max(8, visible - len(line) - 1)
            case = self.case if len(self.case) <= case_width else self.case[:case_width - 3] + "..."
            line += f" {case}"
            self.stream.write("\r" + line[:visible].ljust(visible))
            self.stream.flush()

    def _showwarning(
        self, message: Warning | str, category: type[Warning], filename: str, lineno: int,
        file: TextIO | None = None, line: str | None = None,
    ) -> None:
        if file not in (None, self.stream):
            self._previous_showwarning(message, category, filename, lineno, file, line)
            return
        text = warnings.formatwarning(message, category, filename, lineno, line).rstrip()
        with self._lock:
            visible = max(1, shutil.get_terminal_size((120, 20)).columns - 1)
            self.stream.write("\r" + " " * visible + "\r" + text + "\n")
        self._draw()


def _render(impact: ImpactReport, validation: ValidationResult | None = None) -> str:
    predictor = "/".join(filter(None, (impact.predictor, impact.provider)))
    predictor = f"{predictor} ({impact.model})" if impact.model else predictor
    lines = ["COUNTERFACT-SWE impact report", f"Predictor: {predictor}",
             f"Changed files: {', '.join(impact.changed_files) or 'none'}",
             f"Risk heuristic: {impact.risk_score:.3f} | Uncertainty heuristic: {impact.uncertainty:.3f}",
             f"Recommended action: {impact.recommended_action}", "", "Changed symbols:"]
    lines.extend(f"  - {s['id']} ({s['kind']}, {s['path']}:{s['start_line']})" for s in impact.changed_symbols)
    if not impact.changed_symbols:
        lines.append("  - none mapped")
    lines.append("Affected symbols:")
    lines.extend(f"  - {s['id']} (distance {s['distance']}; {s['reason']})" for s in impact.affected_symbols)
    if not impact.affected_symbols:
        lines.append("  - none found")
    lines.append("Candidate tests:")
    lines.extend(f"  - {t['nodeid']} [{t['selection']}; {t['reason']}]" for t in impact.candidate_tests)
    if not impact.candidate_tests:
        lines.append("  - none found")
    lines.extend(["", *impact.explanations])
    if impact.diagnostics:
        lines.extend(["", "Diagnostics:", *(f"  - {item}" for item in impact.diagnostics)])
    if validation:
        lines.extend(["", "Validation:", f"  Executed: {validation.executed}",
                      f"  Return code: {validation.return_code}",
                      f"  Observed failures: {', '.join(validation.observed_failures) or 'none'}",
                      f"  Confirmed predicted tests: {len(validation.confirmed_impacted_tests)}/{len(validation.selected_tests)}",
                      f"  Selected tests without observed failure: {len(validation.selected_without_observed_failure)}",
                      f"  {validation.note}"])
        if validation.output:
            lines.extend(["", validation.output.rstrip()])
    return "\n".join(lines)


def _render_benchmark(results: list[BenchmarkResult], output: Path) -> str:
    def spread(values: list[float], digits: int = 3) -> str:
        if not values:
            return "n/a"
        return f"{mean(values):.{digits}f}+/-{pstdev(values):.{digits}f}"

    trials = max(result.trial for result in results)
    lines = ["COUNTERFACT-SWE benchmark", f"Cases: {len({result.case_id for result in results})}",
             f"Trials: {trials}", f"Results: {output.resolve()}", ""]
    for result in results:
        metrics = result.metrics
        recall = "n/a" if metrics.failure_recall is None else f"{metrics.failure_recall:.3f}"
        reduction = "n/a" if metrics.test_reduction is None else f"{metrics.test_reduction:.3f}"
        policy_recall = "n/a" if metrics.policy_failure_recall is None else f"{metrics.policy_failure_recall:.3f}"
        policy_reduction = "n/a" if metrics.policy_test_reduction is None else f"{metrics.policy_test_reduction:.3f}"
        runtime_reduction = ("n/a" if metrics.policy_runtime_reduction is None
                             else f"{metrics.policy_runtime_reduction:.3f}")
        speedup = "n/a" if metrics.policy_speedup is None else f"{metrics.policy_speedup:.3f}x"
        label = f"{result.case_id} [trial {result.trial}]" if trials > 1 else result.case_id
        lines.append(
            f"{label}: {result.status} | selected {metrics.selected_tests}/{metrics.total_tests} "
            f"| test reduction {reduction} | failure recall {recall} | missed {len(metrics.missed_failures)} "
            f"| policy {result.impact_report['recommended_action']} reduction {policy_reduction} recall {policy_recall} "
            f"time {metrics.policy_seconds:.3f}s runtime reduction {runtime_reduction} speedup {speedup}"
        )
    if trials > 1:
        lines.append("")
        for case_id in sorted({result.case_id for result in results}):
            group = [result for result in results if result.case_id == case_id]
            reductions = [result.metrics.policy_test_reduction for result in group
                          if result.metrics.policy_test_reduction is not None]
            recalls = [result.metrics.policy_failure_recall for result in group
                       if result.metrics.policy_failure_recall is not None]
            tokens = [int(result.impact_report.get("usage", {}).get("total_tokens", 0)) for result in group]
            latencies = [int(result.impact_report.get("latency_ms") or 0) for result in group]
            policy_times = [result.metrics.policy_seconds for result in group
                            if result.metrics.policy_seconds is not None]
            runtime_reductions = [result.metrics.policy_runtime_reduction for result in group
                                  if result.metrics.policy_runtime_reduction is not None]
            speedups = [result.metrics.policy_speedup for result in group
                        if result.metrics.policy_speedup is not None]
            lines.append(
                f"{case_id} aggregate | policy reduction {spread(reductions)} "
                f"| recall {spread(recalls)} | tokens {spread(tokens, 0)} "
                f"| latency {spread(latencies, 0)} ms | policy time {spread(policy_times)} s "
                f"| runtime reduction {spread(runtime_reductions)} | speedup {spread(speedups)}x"
            )
    return "\n".join(lines)


def _summarize_result(path: Path) -> str:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not rows:
        raise ValueError(f"result file is empty: {path}")
    try:
        metrics = [row["metrics"] for row in rows]
        predictors = {row["impact_report"]["predictor"] for row in rows}
        trials = {int(row.get("trial", 1)) for row in rows}
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid benchmark result file: {path}") from exc

    def aggregate(group: list[dict[str, object]]) -> tuple[float | None, float | None, float | None, float | None, int, int]:
        group_metrics = [row["metrics"] for row in group]
        reductions = [float(item["policy_test_reduction"]) for item in group_metrics
                      if item.get("policy_test_reduction") is not None]
        recalls = [float(item["policy_failure_recall"]) for item in group_metrics
                   if item.get("policy_failure_recall") is not None]
        selected = sum(int(item["policy_selected_tests"]) for item in group_metrics
                       if item.get("policy_selected_tests") is not None)
        total = sum(int(item["total_tests"]) for item in group_metrics
                    if item.get("policy_selected_tests") is not None)
        failures = sum(int(item["full_suite_failures"]) for item in group_metrics
                       if item.get("policy_failure_recall") is not None)
        caught = sum(float(item["policy_failure_recall"]) * int(item["full_suite_failures"])
                     for item in group_metrics if item.get("policy_failure_recall") is not None)
        return (mean(recalls) if recalls else None, caught / failures if failures else None,
                mean(reductions) if reductions else None, 1 - selected / total if total else None,
                selected, total)

    predictor = next(iter(predictors)) if len(predictors) == 1 else "mixed"
    cases = len({str(row["case_id"]) for row in rows})
    errors = sum(row.get("status") != "ok" for row in rows)
    fallbacks = sum(row["impact_report"].get("recommended_action") == "run_full_suite" for row in rows)
    safe = sum(item.get("policy_safe_failure_selection") is True for item in metrics)
    macro_recall, micro_recall, macro_reduction, micro_reduction, selected, total = aggregate(rows)
    trial_metrics = [aggregate([row for row in rows if int(row.get("trial", 1)) == trial])
                     for trial in sorted(trials)]

    def runtime(group: list[dict[str, object]], name: str) -> float | None:
        values = [float(row["metrics"][name]) for row in group if row["metrics"].get(name) is not None]
        return mean(values) if values else None

    runtime_names = (
        "policy_seconds", "policy_runtime_reduction", "policy_speedup",
        "analysis_seconds", "selected_suite_seconds", "full_suite_seconds",
    )
    runtime_values = [runtime(rows, name) for name in runtime_names]
    trial_runtime = [[runtime([row for row in rows if int(row.get("trial", 1)) == trial], name)
                      for trial in sorted(trials)] for name in runtime_names]

    def metric(value: float | None, index: int) -> str:
        values = [item[index] for item in trial_metrics if item[index] is not None]
        if value is None:
            return "n/a"
        return f"{value:.3f}+/-{pstdev(values):.3f}" if len(values) > 1 else f"{value:.3f}"

    def runtime_metric(index: int) -> str:
        value = runtime_values[index]
        values = [item for item in trial_runtime[index] if item is not None]
        if value is None:
            return "n/a"
        return f"{value:.3f}+/-{pstdev(values):.3f}" if len(values) > 1 else f"{value:.3f}"

    summary_speedup = runtime_metric(2)
    selection_sources = Counter(
        str(candidate.get("selection", "unknown")).replace("_", " ")
        for row in rows
        for candidate in row["impact_report"].get("candidate_tests", [])
    )
    source_summary = " | ".join(
        f"{source} {count}" for source, count in sorted(selection_sources.items())
    )
    source_line = f"\n  selection sources {source_summary}" if source_summary else ""
    return (
        f"{path.name} [{predictor}]\n"
        f"  cases {cases} | trials {len(trials)} | rows {len(rows)} | errors {errors} "
        f"| full-suite fallbacks {fallbacks} | safe {safe}/{len(rows)}\n"
        f"  macro recall {metric(macro_recall, 0)} | micro recall {metric(micro_recall, 1)} "
        f"| macro reduction {metric(macro_reduction, 2)} | micro reduction {metric(micro_reduction, 3)} "
        f"| selected {selected}/{total}\n"
        f"  mean policy time {runtime_metric(0)} s | runtime reduction {runtime_metric(1)} "
        f"| speedup {summary_speedup if summary_speedup == 'n/a' else summary_speedup + 'x'}\n"
        f"  mean analysis time {runtime_metric(3)} s | selected suite {runtime_metric(4)} s "
        f"| full suite {runtime_metric(5)} s"
        f"{source_line}"
    )


def _render_summary(paths: list[Path]) -> str:
    return "\n\n".join(["COUNTERFACT-SWE result summary", *(_summarize_result(path) for path in paths)])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="counterfact", description="Predict patch impact before applying a Python diff")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("analyze", "validate"):
        command = sub.add_parser(name)
        command.add_argument("--repo", required=True, type=Path, help="Python repository path")
        command.add_argument("--diff", required=True, type=Path, help="Unified diff file")
        command.add_argument("--predictor", choices=("static", "llm", "hybrid"), default="static")
        command.add_argument("--provider", choices=("openai", "openrouter", "ollama"), default="openai")
        command.add_argument("--model", help="Provider model ID; required with --predictor llm")
        command.add_argument("--json", action="store_true", help="Print machine-readable JSON instead of text")
        if name == "validate":
            command.add_argument("--run-tests", action="store_true", help="Patch a temporary copy and run selected tests")
    benchmark = sub.add_parser("benchmark", help="Evaluate predictions against selected and full pytest runs")
    benchmark.add_argument("--manifest", required=True, type=Path, help="Versioned TOML benchmark manifest")
    benchmark.add_argument("--output", required=True, type=Path, help="Destination JSONL results file")
    benchmark.add_argument(
        "--predictor", choices=(
            "static", "guided-static", "differential-static", "testmon", "testmon-static",
            "llm", "hybrid", "guided-hybrid",
        ), default="static"
    )
    benchmark.add_argument("--provider", choices=("openai", "openrouter", "ollama"), default="openai")
    benchmark.add_argument("--model", help="Provider model ID; required with an LLM predictor")
    benchmark.add_argument("--trials", type=int, default=1, help="Repeated benchmark trials; LLM seeds increment")
    benchmark.add_argument("--seed", type=int, default=0, help="Initial execution and Ollama seed")
    benchmark.add_argument("--temperature", type=float, default=0.0, help="Ollama sampling temperature")
    benchmark.add_argument("--resume", action="store_true", help="Keep completed rows and continue an interrupted run")
    summarize = sub.add_parser("summarize", help="Compare saved benchmark JSONL results")
    summarize.add_argument("results", nargs="+", type=Path, help="Benchmark JSONL result files")
    agent = sub.add_parser("agent", help="Propose and evaluate one auditable candidate patch")
    agent.add_argument("--repo", required=True, type=Path, help="Python repository path")
    agent.add_argument("--issue", required=True, help="User requirement or issue text")
    agent.add_argument("--provider", choices=("openai", "openrouter", "ollama"), default="openai")
    agent.add_argument("--model", required=True, help="Provider model ID")
    agent.add_argument("--trace", required=True, type=Path, help="Append-only JSONL trace path")
    agent.add_argument("--run-tests", action="store_true", help="Run selected tests in a temporary copy")
    agent.add_argument("--structured-edits", action="store_true",
                       help="Generate diffs locally from exact model-proposed replacements")
    agent.add_argument("--max-attempts", type=int, choices=(1, 2), default=1,
                       help="Allow one repair after observed test failures (requires --run-tests)")
    replay = sub.add_parser("evaluate-repair", help="Score saved repair traces with independent pytest checks")
    replay.add_argument("traces", type=Path)
    replay.add_argument("--repo", required=True, type=Path, help="Original checkout used for the traces")
    replay.add_argument("--tests", required=True, type=Path, help="Independent pytest file outside the repository")
    replay.add_argument("--timeout", type=int, default=120, help="Seconds allowed per candidate")
    args = parser.parse_args(argv)
    if args.command == "evaluate-repair":
        from counterfact.benchmark.repair import evaluate_repair

        try:
            print(json.dumps(evaluate_repair(args.traces, args.repo, args.tests, args.timeout), indent=2))
        except (OSError, ValueError) as exc:
            parser.exit(2, f"counterfact: {exc}\n")
        return 0
    if args.command == "summarize":
        try:
            print(_render_summary(args.results))
        except (OSError, ValueError, UnicodeError) as exc:
            parser.exit(2, f"counterfact: {exc}\n")
        return 0
    if args.command == "agent":
        from counterfact.agent import append_trace, run_agent
        from counterfact.model import ProviderModel

        try:
            trace = run_agent(
                args.repo, args.issue, ProviderModel(args.provider, args.model),
                run_tests=args.run_tests, max_attempts=args.max_attempts,
                structured_edits=args.structured_edits,
            )
            append_trace(args.trace, trace)
        except (OSError, ValueError, UnicodeError) as exc:
            parser.exit(2, f"counterfact: {exc}\n")
        print(json.dumps(trace.to_dict(), indent=2))
        return 1 if trace.status == "error" or trace.decision == "revise" else 0
    if args.command == "benchmark":
        if args.predictor in {"llm", "hybrid", "guided-hybrid"} and not args.model:
            parser.error("--model is required with an LLM predictor")
        try:
            manifest = load_manifest(args.manifest)
            completed: set[tuple[str, int]] = set()
            completed_errors = 0
            if args.resume and args.output.is_file():
                for line in args.output.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    report = row.get("impact_report", {})
                    trial = int(row.get("trial", 1))
                    matches = row.get("schema_version") == 2 and report.get("predictor") == args.predictor
                    matches = matches and row.get("execution_seed") == args.seed + trial - 1
                    if args.predictor in {"llm", "hybrid", "guided-hybrid"}:
                        matches = (matches and report.get("provider") == args.provider
                                   and report.get("model") == args.model)
                    if args.provider == "ollama" and args.predictor in {"llm", "hybrid", "guided-hybrid"}:
                        inference = report.get("inference", {})
                        matches = (matches and inference.get("seed") == args.seed + trial - 1
                                   and inference.get("temperature") == args.temperature)
                    if not matches:
                        raise ValueError("existing output does not match this benchmark configuration")
                    completed.add((str(row["case_id"]), trial))
                    completed_errors += row.get("status") != "ok"
            else:
                write_jsonl([], args.output)
            progress = _BenchmarkProgress(
                len(manifest.cases) * args.trials, args.trials, len(completed), completed_errors,
            )
            with progress:
                def save_result(result: BenchmarkResult) -> None:
                    write_jsonl([result], args.output, append=True)
                    progress.result_finished(result)

                results = run_benchmark(
                    manifest, args.predictor, args.provider, args.model,
                    args.trials, args.seed, args.temperature,
                    completed=completed, on_result=save_result, on_case_start=progress.case_started,
                )
        except (OSError, ValueError, UnicodeError) as exc:
            saved = len(args.output.read_text(encoding="utf-8").splitlines()) if args.output.is_file() else 0
            parser.exit(2, f"counterfact: {exc}\n{saved} completed row(s) saved; rerun with --resume.\n")
        if not results:
            print(f"COUNTERFACT-SWE benchmark\nAll {len(completed)} result row(s) are already complete: {args.output.resolve()}")
            return 0
        if progress.enabled:
            print(
                f"COUNTERFACT-SWE benchmark complete\n"
                f"Rows: {progress.completed}/{progress.total} | Errors: {progress.errors}\n"
                f"Results: {args.output.resolve()}"
            )
        else:
            print(_render_benchmark(results, args.output))
        return 0 if all(result.status == "ok" for result in results) else 1
    try:
        graph = build_repository_graph(args.repo)
        diff_text = args.diff.read_text(encoding="utf-8")
        diff = analyze_diff(graph, diff_text)
        if args.predictor in {"llm", "hybrid"}:
            if not args.model:
                parser.error("--model is required with an LLM predictor")
            from counterfact.impact.llm import predict_impact_llm
            impact = predict_impact_llm(
                graph, diff, diff_text, args.model, args.provider,
                include_baseline=args.predictor == "hybrid",
            )
        else:
            impact = predict_impact(graph, diff)
        validation = validate_selected(graph.root, diff.patches, impact, args.run_tests) if args.command == "validate" else None
    except (OSError, ValueError, UnicodeError) as exc:
        parser.exit(2, f"counterfact: {exc}\n")
    if args.json:
        payload = impact.to_dict()
        if validation:
            payload["validation"] = validation.to_dict()
        print(json.dumps(payload, indent=2))
    else:
        print(_render(impact, validation))
    return 0 if validation is None or validation.return_code in (None, 0) else 1


if __name__ == "__main__":
    sys.exit(main())
