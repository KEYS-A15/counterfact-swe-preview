"""Run and independently score the fixed three-task repair development cohort."""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from counterfact.agent import append_trace, run_agent
from counterfact.benchmark.repair import evaluate_repair
from counterfact.model import ModelClient, ProviderModel
from counterfact.validation.runner import copy_repository

ROOT = Path(__file__).resolve().parents[1]
COHORT = ROOT / "benchmarks/repair-development"
SOURCE = ROOT / "examples/sample_repo"
TASKS = {
    "discount-floor": "discount-floor",
    "requested-stock": "requested-stock",
    "receipt-currency": "receipt-currency-visible",
}


@dataclass(frozen=True)
class RepairCase:
    source: Path
    issue: str
    visible: Path
    oracle: Path
    seed_edit: dict[str, str] | None = None


def development_cases() -> dict[str, RepairCase]:
    return {
        task: RepairCase(
            SOURCE, (COHORT / "issues" / f"{issue}.txt").read_text(encoding="utf-8").strip(),
            COHORT / "visible" / f"{task}.py", COHORT / "oracles" / f"{task}.py",
        )
        for task, issue in TASKS.items()
    }


def prepare_case_checkout(case: RepairCase, repo: Path) -> None:
    copy_repository(case.source, repo)
    (repo / "tests").mkdir(exist_ok=True)
    shutil.copyfile(case.visible, repo / "tests/test_visible_requirement.py")


def pilot_steps(
    client: ModelClient, output: Path, trials: int, *, revision: str, label: str = "",
    tasks: tuple[str, ...] = tuple(TASKS),
    cases: dict[str, RepairCase] | None = None,
) -> Iterator[dict]:
    if trials < 1:
        raise ValueError("At least one trial is required")
    cases = development_cases() if cases is None else cases
    if any(output.resolve().is_relative_to(cases[task].source.resolve()) for task in tasks):
        raise ValueError("Output must be outside the source checkout")
    output.mkdir(parents=True)
    metadata = {
        "revision": revision,
        "model": dict(client.identity),
        "tasks": list(tasks),
        "trials": trials,
        "seeds": list(range(trials)),
        "temperature": 0,
        "max_attempts": 2,
        "structured_edits": True,
    }
    (output / "run.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")

    summary = dict.fromkeys(
        ("runs", "repairs", "first_passes", "final_passes", "gains", "regressions", "unscored_pairs",
         "agent_errors", "invalid_model_outputs", "empty_model_replies", "duplicate_repairs",
         "repair_tokens", "repair_seconds",
         "unknown_repair_tokens"),
        0,
    )
    for seed in range(trials):
        for task in tasks:
            case = cases[task]
            print(f"Trial {seed + 1}/{trials} | {task}{label}", file=sys.stderr, flush=True)
            trace_path = output / f"{task}-{seed}.trace.jsonl"
            with tempfile.TemporaryDirectory(prefix="counterfact-pilot-") as directory:
                repo = Path(directory) / "repo"
                prepare_case_checkout(case, repo)
                trace = run_agent(repo, case.issue, client, run_tests=True, max_attempts=2,
                                  structured_edits=True, seed=seed)
                append_trace(trace_path, trace)
                score = evaluate_repair(trace_path, repo, case.oracle)

            row = score["rows"][0]
            invalid_output = trace.attempts[-1].invalid_model_output
            row.update(task=task, seed=seed, stop_reason=trace.stop_reason, trace=trace_path.name,
                       invalid_model_output=invalid_output)
            if trace.attempts[-1].invalid_output_reason is not None:
                row["invalid_output_reason"] = trace.attempts[-1].invalid_output_reason
            if trace.attempts[-1].model_error_details is not None:
                row["model_error_details"] = trace.attempts[-1].model_error_details
            with (output / "scores.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
            for key in ("runs", "repairs", "first_passes", "final_passes", "gains", "regressions", "unscored_pairs"):
                summary[key] += score[key]
            summary["agent_errors"] += trace.status == "error"
            summary["invalid_model_outputs"] += invalid_output
            summary["empty_model_replies"] += "model_error_details" in row
            summary["duplicate_repairs"] += trace.stop_reason == "duplicate_candidate"
            summary["repair_tokens"] += row["repair_tokens"] or 0
            summary["unknown_repair_tokens"] += row["repair_tokens"] is None
            summary["repair_seconds"] += row["repair_seconds"] or 0
            yield row

    report = {**metadata, **summary}
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def run_pilot(client: ModelClient, output: Path, trials: int, *, revision: str) -> dict:
    for _ in pilot_steps(client, output, trials, revision=revision):
        pass
    return json.loads((output / "summary.json").read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("ollama", "openai", "openrouter"), default="ollama")
    parser.add_argument("--model", required=True)
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--output", required=True, type=Path, help="A new directory for the pilot artifacts")
    args = parser.parse_args()
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        report = run_pilot(ProviderModel(args.provider, args.model), args.output, args.trials, revision=revision)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"repair pilot: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
