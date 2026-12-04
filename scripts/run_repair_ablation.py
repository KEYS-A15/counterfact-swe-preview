"""Compare one basic retry with one evidence-guided repair on each frozen candidate."""

import argparse
import ast
import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path

from counterfact.agent import EDIT_SCHEMA, FORECAST_SCHEMA
from counterfact.model import ModelClient, ModelReply, ProviderModel
if __package__:
    from .run_repair_pilot import COHORT, ROOT, SOURCE, TASKS, RepairCase, development_cases, pilot_steps
else:
    from run_repair_pilot import COHORT, ROOT, SOURCE, TASKS, RepairCase, development_cases, pilot_steps


MAX_OUTPUT_TOKENS = 2048
BLOCK_FIELDS = ("block_id", "new_text")
BLOCK_SCHEMA = {
    "type": "object",
    "properties": {"edits": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {field: {"type": "string"} for field in BLOCK_FIELDS},
            "required": list(BLOCK_FIELDS),
            "additionalProperties": False,
        },
    }},
    "required": ["edits"],
    "additionalProperties": False,
}
BLOCK_INSTRUCTIONS = (
    "Return edits with a block_id from editable_blocks and the complete replacement function as new_text. "
    "Use repository_source for the original function and preserve its indentation. "
    "Return at most one replacement per file. Omit Markdown fences."
)
FORECAST = {
    "plan": "Update the implementation and check the visible requirement.",
    "forecasts": [{
        "obligation_id": "user:1",
        "contradiction": "A partial fix may miss the requirement.",
        "evidence": "Run the visible regression test.",
    }],
}


def _source_blocks(source_dir: Path, files: list[Path]) -> dict[str, tuple[str, str]]:
    blocks = {}
    # shortcut: top-level functions only, extend when cases require methods or nested functions
    for file in sorted(files):
        path = file.relative_to(source_dir).as_posix()
        source = file.read_text(encoding="utf-8")
        lines = source.splitlines()
        for node in ast.parse(source).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                block_id = f"{path}:{node.name}"
                if block_id in blocks:
                    raise ValueError(f"Ambiguous source block: {block_id}")
                start = min(part.lineno for part in [node, *node.decorator_list])
                blocks[block_id] = (path, "\n".join(lines[start - 1:node.end_lineno]))
    return blocks


def _resolve_blocks(reply: ModelReply, blocks: dict[str, tuple[str, str]]) -> ModelReply:
    if reply.truncated:
        return reply

    def reject(reason: str) -> ModelReply:
        return replace(reply, text='{"edits":[]}', invalid_output_reason=reason)

    try:
        data = json.loads(reply.text)
    except json.JSONDecodeError:
        return reject("invalid_json")
    if not isinstance(data, dict) or set(data) != {"edits"} or not isinstance(data["edits"], list):
        return reject("invalid_edit_list")
    if not data["edits"]:
        return reject("empty_edits")
    resolved = []
    seen_paths = set()
    for edit in data["edits"]:
        if (not isinstance(edit, dict) or set(edit) != set(BLOCK_FIELDS)
                or not all(isinstance(edit[field], str) and edit[field].strip() for field in BLOCK_FIELDS)):
            return reject("invalid_edit_fields")
        block_id = edit["block_id"]
        if block_id not in blocks:
            return reject("unknown_block_id")
        path, old_text = blocks[block_id]
        if path in seen_paths:
            return reject("multiple_edits_per_file")
        seen_paths.add(path)
        new_text = edit["new_text"].rstrip("\n")
        try:
            body = ast.parse(new_text).body
        except (SyntaxError, ValueError):
            return reject("invalid_replacement_syntax")
        if (len(body) != 1 or not isinstance(body[0], (ast.FunctionDef, ast.AsyncFunctionDef))
                or body[0].name != block_id.rsplit(":", 1)[1]):
            return reject("wrong_function_block")
        resolved.append({"path": path, "old_text": old_text, "new_text": new_text})
    return replace(reply, text=json.dumps({"edits": resolved}))


def _paired_outcome(basic: dict, evidence: dict) -> str:
    if any(row["final"]["status"] == "evaluation_error"
           or (row["stop_reason"] == "error" and not row["invalid_model_output"])
           for row in (basic, evidence)):
        return "unscored"
    return {
        (False, True): "evidence_only",
        (True, False): "basic_only",
        (True, True): "both_pass",
        (False, False): "neither_pass",
    }[basic["final"]["status"] == "pass", evidence["final"]["status"] == "pass"]


class SeededRepair:
    def __init__(self, client: ModelClient, edits: dict | None, requests: Path, *,
                 include_evidence: bool, blocks: dict[str, dict[str, tuple[str, str]]] | None):
        self.client = client
        self.edits = edits
        self.requests = requests
        self.include_evidence = include_evidence
        self.blocks = blocks
        self.identity = dict(client.identity)
        self.initial_context: dict[str, object] | None = None

    def generate(self, instructions, prompt, schema, **settings) -> ModelReply:
        context = json.loads(prompt)
        if schema == FORECAST_SCHEMA:
            response = FORECAST
        elif schema == EDIT_SCHEMA:
            if "repair_feedback" in context:
                feedback = context.pop("repair_feedback")
                evidence, separator, patch = feedback.partition("\n\nPrevious candidate diff:\n")
                if not separator or not patch or not evidence.startswith("Failing tests:\n"):
                    raise RuntimeError("The repair feedback format changed")
                context["previous_candidate_diff"] = patch
                context["repair_instruction"] = (
                    "Revise the previous candidate to satisfy the obligation. "
                    "Return a complete set of edits against the original repository."
                )
                if self.include_evidence:
                    context["failure_evidence"] = evidence
            elif self.edits is not None:
                response = {"edits": [self.edits[context["issue"]]]}
                return ModelReply(json.dumps(response), str(self.identity["model"]))
            else:
                self.initial_context = dict(context)
            if self.blocks is not None:
                blocks = self.blocks[context["issue"]]
                context["editable_blocks"] = list(blocks)
                instructions, schema = BLOCK_INSTRUCTIONS, BLOCK_SCHEMA
            prompt = json.dumps(context)
            request = {"issue": context["issue"], **settings,
                       "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()}
            with self.requests.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(request) + "\n")
            reply = self.client.generate(instructions, prompt, schema, **settings)
            return _resolve_blocks(reply, blocks) if self.blocks is not None else reply
        else:
            raise RuntimeError("Unexpected model schema in the repair experiment")
        return ModelReply(json.dumps(response), str(self.identity["model"]))


def run_ablation(
    client: ModelClient, output: Path, trials: int, *, revision: str,
    block_edits: bool = False, task: str | None = None,
    cases: dict[str, RepairCase] | None = None,
) -> dict:
    if trials < 1:
        raise ValueError("At least one trial is required")
    development = cases is None
    cases = development_cases() if development else cases
    if any(output.resolve().is_relative_to(case.source.resolve()) for case in cases.values()):
        raise ValueError("Output must be outside the source checkout")
    if task is not None and task not in cases:
        raise ValueError(f"Unknown repair task: {task}")
    tasks = tuple(cases) if task is None else (task,)
    indexed_tasks = [(index, name) for index, name in enumerate(cases) if name in tasks]
    fixtures = json.loads((COHORT / "incomplete-edits.json").read_text(encoding="utf-8")) if development else {}
    edits = {cases[name].issue: fixtures.get(name) or cases[name].seed_edit for name in tasks}
    blocks = None
    if block_edits:
        if development:
            catalog = _source_blocks(SOURCE, list((SOURCE / "shop").glob("*.py")))
            blocks = dict.fromkeys(edits, catalog)
        else:
            blocks = {cases[name].issue: _source_blocks(cases[name].source, list(cases[name].source.glob("*.py")))
                      for name in tasks}
    output.mkdir(parents=True)
    arm_names = ("basic", "evidence")
    steps = {}
    for arm in arm_names:
        arm_path = output / arm
        seeded = SeededRepair(client, edits, arm_path / "requests.jsonl",
                              include_evidence=arm == "evidence", blocks=blocks)
        steps[arm] = pilot_steps(seeded, arm_path, trials, revision=revision, label=f" | {arm}",
                                 tasks=tasks, cases=cases)
    counts = dict.fromkeys(("evidence_only", "basic_only", "both_pass", "neither_pass", "unscored"), 0)
    first_arm_counts = dict.fromkeys(arm_names, 0)
    with (output / "pairs.jsonl").open("x", encoding="utf-8") as pairs:
        for seed in range(trials):
            for index, task in indexed_tasks:
                order = arm_names[::-1] if (seed + index) % 2 else arm_names
                rows = {}
                for arm in order:
                    row = next(steps[arm])
                    if (row["task"], row["seed"]) != (task, seed):
                        raise ValueError("Repair scores have mismatched task or seed")
                    if not row["repair_attempted"] or row["first"]["status"] != "fail":
                        raise ValueError(f"Seeded candidate for {task} must trigger repair and fail the oracle")
                    rows[arm] = row
                outcome = _paired_outcome(rows["basic"], rows["evidence"])
                counts[outcome] += 1
                first_arm_counts[order[0]] += 1
                pairs.write(json.dumps({"task": task, "seed": seed, "first_arm": order[0],
                                        "outcome": outcome}) + "\n")
                pairs.flush()

    arms = {}
    for arm in arm_names:
        if next(steps[arm], None) is not None:
            raise ValueError("Unexpected extra repair score")
        arms[arm] = json.loads((output / arm / "summary.json").read_text(encoding="utf-8"))
    report = {"revision": revision, "model": dict(client.identity), "trials": trials, "tasks": list(tasks),
              "repair_edit_format": "block-id" if block_edits else "exact-text",
              "paired_outcomes": counts, "first_arm_counts": first_arm_counts, "arms": arms}
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("ollama", "openai", "openrouter"), default="ollama")
    parser.add_argument("--model", required=True)
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--task", choices=tuple(TASKS), help="Rerun only this task with the original arm order")
    parser.add_argument("--block-edits", action="store_true", help="Use clean-source function IDs for repair replies")
    parser.add_argument("--output", required=True, type=Path, help="A new directory for both arms")
    args = parser.parse_args()
    try:
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        report = run_ablation(
            ProviderModel(args.provider, args.model, max_output_tokens=MAX_OUTPUT_TOKENS),
            args.output, args.trials, revision=revision, block_edits=args.block_edits, task=args.task,
        )
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(2, f"repair ablation: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
