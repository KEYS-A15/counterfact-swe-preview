"""Run the paired repair experiment on pinned, function-level historical bugs."""

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

from counterfact.agent import AgentLoopTrace, AgentTrace, _repair_candidate, append_trace, run_agent
from counterfact.benchmark.repair import evaluate_repair
from counterfact.model import ModelClient, ModelReply, ProviderModel
if __package__:
    from .run_repair_ablation import MAX_OUTPUT_TOKENS, SeededRepair, _paired_outcome, _source_blocks, run_ablation
    from .run_repair_pilot import ROOT, RepairCase, prepare_case_checkout
else:
    from run_repair_ablation import MAX_OUTPUT_TOKENS, SeededRepair, _paired_outcome, _source_blocks, run_ablation
    from run_repair_pilot import ROOT, RepairCase, prepare_case_checkout


def _upstream(repo: Path, revision: str, path: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{revision}:{path}"],
        capture_output=True, encoding="utf-8",
    )
    if result.returncode:
        raise ValueError(f"Cannot read {path} at {revision} from {repo}: {result.stderr.strip()}")
    return result.stdout


def _function(source: str, name: str) -> str:
    nodes = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(nodes) != 1 or nodes[0].decorator_list:
        raise ValueError(f"Expected one undecorated top-level function named {name}")
    node = nodes[0]
    lines = source.splitlines()[node.lineno - 1:node.end_lineno]
    if ast.get_docstring(node, clean=False) is not None:
        doc = node.body[0]
        del lines[doc.lineno - node.lineno:doc.end_lineno - node.lineno + 1]
    return "\n".join(lines)


def _prepare(manifest: dict, base: Path, directory: Path) -> tuple[dict, dict]:
    cases, references = {}, {}
    for row in manifest["cases"]:
        task, pin = row["id"], row["fix"]
        if not re.fullmatch(r"[a-z][a-z0-9-]*", task) or task in cases:
            raise ValueError(f"Invalid or repeated task ID: {task}")
        if not re.fullmatch(r"[a-f0-9]{40}", pin):
            raise ValueError(f"{task}: fix must be a full Git commit ID")
        issue = row["issue"].strip()
        if not issue or issue in references:
            raise ValueError(f"{task}: issue must be nonempty and unique")
        repo = (base / row["repository"]).resolve()
        before = _upstream(repo, pin + "^", row["path"])
        after = _upstream(repo, pin, row["path"])
        name = row["function"]
        original, fixed = _function(before, name), _function(after, name)
        old, new = row["seed_from"], row["seed_to"]
        if not old or original.count(old) != 1:
            raise ValueError(f"{task}: seed anchor must match once in the buggy function")
        incomplete = original.replace(old, new, 1)
        if incomplete in (original, fixed):
            raise ValueError(f"{task}: expected a distinct incomplete repair")

        folder = directory / task
        source = folder / "source"
        source.mkdir(parents=True)
        parts = [row.get("prelude", ""), *(_function(before, item) for item in row.get("helpers", [])), original]
        (source / "target.py").write_text("\n\n".join(filter(None, parts)) + "\n", encoding="utf-8")
        visible, oracle = folder / "visible.py", folder / "test_oracle.py"
        visible.write_text(row["visible"], encoding="utf-8")
        oracle.write_text(row["oracle"], encoding="utf-8")
        cases[task] = RepairCase(source, issue, visible, oracle, {
            "path": "target.py", "old_text": original, "new_text": incomplete,
        })
        references[issue] = {"edits": [{"block_id": f"target.py:{name}", "new_text": fixed}]}
    if not cases:
        raise ValueError("Manifest has no repair cases")
    return cases, references


class ReferenceModel:
    identity = {"provider": "offline", "model": "upstream-fixes"}

    def __init__(self, references: dict):
        self.references = references

    def generate(self, instructions, prompt, schema, **settings) -> ModelReply:
        issue = json.loads(prompt)["issue"]
        return ModelReply(json.dumps(self.references[issue]), "upstream-fixes")


def _record_attempt(directory: Path, repo: Path, case: RepairCase,
                    task: str, seed: int, trace: AgentLoopTrace) -> dict:
    path = directory / f"{task}-{seed}.trace.jsonl"
    append_trace(path, trace)
    row = evaluate_repair(path, repo, case.oracle)["rows"][0]
    final = trace.attempts[-1]
    row.update(task=task, seed=seed, stop_reason=trace.stop_reason,
               invalid_model_output=final.invalid_model_output, model_error_details=final.model_error_details,
               invalid_output_reason=final.invalid_output_reason)
    with (directory / "scores.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + "\n")
    return row


def _invalid_reason(attempt: AgentTrace) -> str:
    if attempt.invalid_output_reason:
        return attempt.invalid_output_reason
    if attempt.model_error_details is not None:
        return "empty_reply"
    if attempt.truncated:
        return "output_truncated"
    return "invalid_candidate"


def run_model_first(
    client: ModelClient, output: Path, trials: int, *, revision: str, cases: dict[str, RepairCase],
) -> dict:
    if trials < 1 or not cases:
        raise ValueError("At least one trial and task are required")
    if any(output.resolve().is_relative_to(case.source.resolve()) for case in cases.values()):
        raise ValueError("Output must be outside the source checkout")
    output.mkdir(parents=True)
    arms = ("basic", "evidence")
    for name in ("initial", *arms):
        (output / name).mkdir()
    initial = Counter(dict.fromkeys(("eligible", "visible_pass", "invalid_candidate", "error", "no_visible_failure"), 0))
    initial_invalid_reasons: Counter[str] = Counter()
    repair_invalid_reasons: dict[str, Counter[str]] = {arm: Counter() for arm in arms}
    paired = Counter(dict.fromkeys(("both_pass", "basic_only", "evidence_only", "neither_pass", "unscored"), 0))
    first_arm_counts = dict.fromkeys(arms, 0)
    arm_stats = {arm: Counter(dict.fromkeys(("attempts", "passes", "gains", "regressions", "duplicate_repairs",
                                            "invalid_model_outputs", "empty_model_replies", "repair_tokens",
                                            "unknown_repair_tokens", "repair_seconds"), 0)) for arm in arms}
    initial_oracle_passes = visible_pass_oracle_fail = initial_tokens = unknown_initial_tokens = 0
    catalogs = {case.issue: _source_blocks(case.source, list(case.source.glob("*.py"))) for case in cases.values()}
    with (output / "pairs.jsonl").open("x", encoding="utf-8") as pairs:
        for seed in range(trials):
            for index, (task, case) in enumerate(cases.items()):
                print(f"Trial {seed + 1}/{trials} | {task} | initial", file=sys.stderr, flush=True)
                with tempfile.TemporaryDirectory(prefix="counterfact-model-first-") as directory:
                    repo = Path(directory) / "repo"
                    prepare_case_checkout(case, repo)
                    proposal = SeededRepair(client, None, output / "initial" / "requests.jsonl",
                                            include_evidence=False, blocks=catalogs)
                    first = run_agent(repo, case.issue, proposal, run_tests=True, structured_edits=True, seed=seed)
                    row = _record_attempt(output / "initial", repo, case, task, seed,
                                          AgentLoopTrace([first], first.decision))
                    first_score = row["final"]["status"]
                    initial_oracle_passes += first_score == "pass"
                    initial_tokens += row["first_tokens"] or 0
                    unknown_initial_tokens += row["first_tokens"] is None
                    if first.invalid_model_output or first_score == "invalid_candidate":
                        initial["invalid_candidate"] += 1
                        initial_invalid_reasons[_invalid_reason(first)] += 1
                        continue
                    if first.status == "error":
                        initial["error"] += 1
                        continue
                    if first.decision == "candidate_passed":
                        initial["visible_pass"] += 1
                        visible_pass_oracle_fail += first_score == "fail"
                        continue
                    failures = (first.validation or {}).get("observed_failures", [])
                    if first.decision != "revise" or not any(
                        node.startswith("tests/test_visible_requirement.py::") for node in failures
                    ):
                        initial["no_visible_failure"] += 1
                        continue
                    initial["eligible"] += 1
                    context = proposal.initial_context
                    if context is None:
                        raise RuntimeError("Initial repair context was not recorded")
                    order = arms[::-1] if (seed + index) % 2 else arms
                    first_arm_counts[order[0]] += 1
                    rows = {}
                    for arm in order:
                        print(f"Trial {seed + 1}/{trials} | {task} | {arm}", file=sys.stderr, flush=True)
                        repair_client = SeededRepair(client, None, output / arm / "requests.jsonl",
                                                     include_evidence=arm == "evidence", blocks=catalogs)
                        trace = _repair_candidate(repo, repair_client, first, context, seed, 0, True)
                        score = rows[arm] = _record_attempt(output / arm, repo, case, task, seed, trace)
                        final = score["final"]["status"]
                        stats = arm_stats[arm]
                        stats["attempts"] += 1
                        stats["passes"] += final == "pass"
                        stats["gains"] += first_score == "fail" and final == "pass"
                        stats["regressions"] += first_score == "pass" and (
                            final in {"fail", "invalid_candidate"} or score["invalid_model_output"]
                        )
                        stats["duplicate_repairs"] += trace.stop_reason == "duplicate_candidate"
                        stats["invalid_model_outputs"] += score["invalid_model_output"]
                        if score["invalid_model_output"] or final == "invalid_candidate":
                            repair_invalid_reasons[arm][_invalid_reason(trace.attempts[-1])] += 1
                        stats["empty_model_replies"] += score["model_error_details"] is not None
                        stats["repair_tokens"] += score["repair_tokens"] or 0
                        stats["unknown_repair_tokens"] += score["repair_tokens"] is None
                        stats["repair_seconds"] += score["repair_seconds"] or 0
                    outcome = _paired_outcome(rows["basic"], rows["evidence"])
                    paired[outcome] += 1
                    pairs.write(json.dumps({"task": task, "seed": seed, "first_arm": order[0],
                                            "initial_oracle": first_score, "outcome": outcome}) + "\n")
                    pairs.flush()
    return {"revision": revision, "model": dict(client.identity), "trials": trials, "tasks": list(cases),
            "first_candidate": "model", "repair_edit_format": "block-id",
            "initial_outcomes": dict(initial), "initial_oracle_passes": initial_oracle_passes,
            "initial_invalid_reasons": dict(initial_invalid_reasons),
            "visible_pass_oracle_fail": visible_pass_oracle_fail,
            "initial_tokens": initial_tokens, "unknown_initial_tokens": unknown_initial_tokens,
            "paired_outcomes": dict(paired), "first_arm_counts": first_arm_counts,
            **{arm: {**stats, "invalid_reasons": dict(repair_invalid_reasons[arm])}
               for arm, stats in arm_stats.items()}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--validate-only", action="store_true", help="Check seeds and upstream fixes without model calls")
    mode.add_argument("--model")
    parser.add_argument("--provider", choices=("ollama", "openai", "openrouter"), default="ollama")
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument("--model-first", action="store_true",
                        help="Generate the first patch and pair repairs only after a visible test failure")
    args = parser.parse_args()
    if args.model_first and args.validate_only:
        parser.error("--model-first requires --model")
    try:
        raw = args.manifest.read_bytes()
        manifest = tomllib.loads(raw.decode("utf-8"))
        if manifest.get("version") != 1:
            raise ValueError("Expected repair manifest version 1")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        with tempfile.TemporaryDirectory(prefix="counterfact-history-") as folder:
            cases, references = _prepare(manifest, args.manifest.resolve().parent, Path(folder))
            client = (ReferenceModel(references) if args.validate_only
                      else ProviderModel(args.provider, args.model, max_output_tokens=MAX_OUTPUT_TOKENS))
            trials = 1 if args.validate_only else args.trials
            if args.model_first:
                report = run_model_first(client, args.output, trials, revision=revision, cases=cases)
            else:
                report = run_ablation(client, args.output, trials, revision=revision, block_edits=True, cases=cases)
        report["manifest_sha256"] = hashlib.sha256(raw).hexdigest()
        report["source_revisions"] = {row["id"]: row["fix"] for row in manifest["cases"]}
        (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if args.validate_only:
            for arm in ("basic", "evidence"):
                scores = (args.output / arm / "scores.jsonl").read_text(encoding="utf-8")
                for line in scores.splitlines():
                    row = json.loads(line)
                    if row["stop_reason"] != "candidate_passed" or row["final"]["status"] != "pass":
                        raise ValueError(f"{row['task']}: upstream fix did not pass visible and independent tests")
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"held-out repair: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
