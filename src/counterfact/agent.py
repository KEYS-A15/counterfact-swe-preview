"""One bounded, auditable candidate-patch attempt."""

from __future__ import annotations

import hashlib
import json
from difflib import unified_diff
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from counterfact.diff.analyzer import analyze_diff
from counterfact.graph.builder import build_repository_graph
from counterfact.graph.repository import discover_python_files
from counterfact.impact.predictor import predict_impact
from counterfact.model import EmptyModelReplyError, ModelClient
from counterfact.validation.runner import ValidationResult, validate_selected


METHOD_VERSION = "counterfact-agent-v0.1"
STRUCTURED_METHOD_VERSION = "counterfact-agent-structured-v0.1"
FORECAST_SCHEMA = {
    "type": "object",
    "properties": {
        "plan": {"type": "string", "minLength": 1},
        "forecasts": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "obligation_id": {"type": "string"},
                    "contradiction": {"type": "string", "minLength": 1},
                    "evidence": {"type": "string", "minLength": 1},
                },
                "required": ["obligation_id", "contradiction", "evidence"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["plan", "forecasts"],
    "additionalProperties": False,
}
PATCH_SCHEMA = {
    "type": "object",
    "properties": {"patch": {"type": "string", "minLength": 1}},
    "required": ["patch"],
    "additionalProperties": False,
}
EDIT_SCHEMA = {
    "type": "object",
    "properties": {"edits": {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
            },
            "required": ["path", "old_text", "new_text"],
            "additionalProperties": False,
        },
    }},
    "required": ["edits"],
    "additionalProperties": False,
}
FORECAST_INSTRUCTIONS = (
    "Create a bounded edit plan and one concrete contradiction forecast for every supplied obligation before "
    "seeing source evidence. Cite only obligation IDs supplied by the host. The evidence field names the source "
    "or executable evidence that would support or contradict the forecast."
)
PATCH_INSTRUCTIONS = (
    "Use the recorded plan, forecasts, and bounded repository evidence to propose one minimal unified diff. "
    "Return only the structured patch field and do not claim the patch is verified."
)
EDIT_INSTRUCTIONS = (
    "Use the recorded plan, forecasts, and repository source to propose exact text replacements. "
    "Return edits with path, old_text, and new_text. Use the exact repository-relative path shown in the source. "
    "Copy old_text verbatim, including indentation and line breaks, from one unique occurrence in the original file. "
    "Return at most one replacement per file. Include enough unchanged surrounding text to group changes in one file. "
    "Keep the replacement minimal and do not wrap the text in Markdown fences."
)


@dataclass(slots=True)
class AgentTrace:
    method_version: str
    started_at: str
    finished_at: str
    status: str
    issue: str
    obligations: list[dict[str, str]]
    inspected_files: list[str]
    prompt_sha256: list[str]
    provider: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    truncated: bool = False
    plan: str | None = None
    forecasts: list[dict[str, str]] = field(default_factory=list)
    patch: str | None = None
    impact: dict[str, object] | None = None
    validation: dict[str, object] | None = None
    decision: str = "error"
    error: str | None = None
    invalid_model_output: bool = False
    invalid_output_reason: str | None = None
    model_error_details: dict[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _snapshot(repo: Path, budget: int) -> tuple[str, list[str]]:
    if budget <= 0:
        raise ValueError("source_budget_chars must be positive")
    parts: list[str] = []
    paths: list[str] = []
    remaining = budget
    for path in discover_python_files(repo):
        relative = path.relative_to(repo.resolve()).as_posix()
        block = f"## {relative}\n{path.read_text(encoding='utf-8')}\n"
        if remaining <= 0:
            break
        fragment = block[:remaining]
        if fragment:
            parts.append(fragment)
            paths.append(relative)
            remaining -= len(fragment)
    return "".join(parts), paths


def _object(text: str) -> dict[str, object]:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Model returned invalid proposal JSON at position {exc.pos}") from exc
    if not isinstance(value, dict):
        raise ValueError("Model proposal must be an object")
    return value


def _forecast(text: str, obligation_ids: set[str]) -> tuple[str, list[dict[str, str]]]:
    value = _object(text)
    plan = value.get("plan")
    raw_forecasts = value.get("forecasts")
    if not isinstance(plan, str) or not plan.strip():
        raise ValueError("Model proposal requires a nonempty plan")
    if not isinstance(raw_forecasts, list) or not raw_forecasts:
        raise ValueError("Model proposal requires forecasts")
    forecasts: list[dict[str, str]] = []
    covered: set[str] = set()
    for item in raw_forecasts:
        if not isinstance(item, dict):
            raise ValueError("Model forecast must be an object")
        obligation_id = item.get("obligation_id")
        contradiction = item.get("contradiction")
        evidence = item.get("evidence")
        if not isinstance(obligation_id, str) or obligation_id not in obligation_ids:
            raise ValueError(f"Model forecast cites unknown obligation: {obligation_id}")
        if not isinstance(contradiction, str) or not contradiction.strip():
            raise ValueError("Model forecast requires a contradiction")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError("Model forecast requires evidence")
        forecasts.append({
            "obligation_id": obligation_id,
            "contradiction": contradiction,
            "evidence": evidence,
        })
        covered.add(obligation_id)
    missing = obligation_ids - covered
    if missing:
        raise ValueError(f"Model proposal omitted forecast for obligation: {sorted(missing)[0]}")
    return plan, forecasts


def _patch(text: str) -> str:
    patch = _object(text).get("patch")
    if not isinstance(patch, str) or not patch.strip():
        raise ValueError("Model proposal requires a nonempty patch")
    return patch


def _edit_patch(repo: Path, inspected_files: list[str], text: str) -> str:
    edits = _object(text).get("edits")
    if not isinstance(edits, list) or not edits:
        raise ValueError("Model proposal requires at least one edit")
    seen: set[str] = set()
    diff: list[str] = []
    for edit in edits:
        if not isinstance(edit, dict) or set(edit) != {"path", "old_text", "new_text"}:
            raise ValueError("Each edit requires path, old_text, and new_text")
        path, old, new = (edit[key] for key in ("path", "old_text", "new_text"))
        if not all(isinstance(value, str) for value in (path, old, new)) or not old:
            raise ValueError("Edit fields must be strings with nonempty old_text")
        if path not in inspected_files:
            raise ValueError("Edit must target an inspected Python file")
        target = repo / path
        if not target.is_file() or target.resolve() != target:
            raise ValueError("Edit path must point to a regular file in the checkout")
        if path in seen:
            raise ValueError("Only one edit per file is supported")
        seen.add(path)
        source = target.read_text(encoding="utf-8")
        start = source.find(old)
        if start < 0 or source.find(old, start + 1) >= 0:
            raise ValueError(f"Edit old_text must match exactly once in {path}")
        updated = source[:start] + new + source[start + len(old):]
        # The existing patch engine works with LF-terminated source lines.
        if updated and (not updated.endswith("\n") or updated != "\n".join(updated.splitlines()) + "\n"):
            raise ValueError(f"Edit must produce LF-terminated text in {path}")
        diff.extend(unified_diff(
            source.splitlines(), updated.splitlines(), f"a/{path}", f"b/{path}", lineterm="",
        ))
    if not diff:
        raise ValueError("Model edits make no changes")
    return "\n".join(diff) + "\n"


def run_agent(
    repo: Path,
    issue: str,
    client: ModelClient,
    *,
    run_tests: bool = False,
    seed: int = 0,
    temperature: float = 0.0,
    source_budget_chars: int = 24_000,
    max_attempts: int = 1,
    structured_edits: bool = False,
) -> AgentTrace | AgentLoopTrace:
    if max_attempts not in (1, 2):
        raise ValueError("max_attempts must be 1 or 2")
    if max_attempts == 2 and not run_tests:
        raise ValueError("Repair requires run_tests=True")
    if not issue.strip():
        raise ValueError("issue must be nonempty")
    if source_budget_chars <= 0:
        raise ValueError("source_budget_chars must be positive")
    repo = repo.resolve()
    started = datetime.now(timezone.utc).isoformat()
    obligation = {"id": "user:1", "text": issue.strip(), "source": "user"}
    repository_files = [path.relative_to(repo).as_posix() for path in discover_python_files(repo)]
    forecast_prompt = json.dumps({
        "issue": issue.strip(),
        "obligations": [obligation],
        "repository_files": repository_files,
    })
    forecast_hash = hashlib.sha256(forecast_prompt.encode()).hexdigest()
    identity = client.identity
    provider = str(identity.get("provider", "unknown"))
    model = str(identity.get("model", "unknown"))
    trace = AgentTrace(
        STRUCTURED_METHOD_VERSION if structured_edits else METHOD_VERSION,
        started, started, "error", issue.strip(), [obligation], [],
        [forecast_hash], provider, model,
    )
    try:
        forecast_reply = client.generate(
            FORECAST_INSTRUCTIONS, forecast_prompt, FORECAST_SCHEMA,
            seed=seed, temperature=temperature,
        )
        trace.model = forecast_reply.model
        trace.usage = dict(forecast_reply.usage)
        trace.truncated = forecast_reply.truncated
        if forecast_reply.truncated:
            raise ValueError("Model forecast was truncated")
        trace.plan, trace.forecasts = _forecast(forecast_reply.text, {obligation["id"]})
        source, trace.inspected_files = _snapshot(repo, source_budget_chars)
        context = {
            "issue": issue.strip(),
            "obligations": [obligation],
            "plan": trace.plan,
            "forecasts": trace.forecasts,
            "repository_source": source,
        }
        if max_attempts == 2:
            return _repair_loop(repo, client, trace, context, seed, temperature, structured_edits)
        _candidate(repo, client, trace, context, run_tests, seed, temperature, structured_edits)
    except (OSError, UnicodeError, ValueError) as exc:
        trace.error = str(exc)[:1000]
    trace.finished_at = datetime.now(timezone.utc).isoformat()
    if max_attempts == 2:
        return AgentLoopTrace([trace], "error")
    return trace


def _decision(validation: ValidationResult) -> str:
    if not validation.executed:
        return "verification_required"
    if validation.return_code == 0:
        return "candidate_passed"
    if validation.return_code == 1 and validation.observed_failures:
        return "revise"
    return "verification_required"


def _candidate(
    repo: Path, client: ModelClient, trace: AgentTrace,
    context: dict[str, object], run_tests: bool, seed: int, temperature: float,
    structured_edits: bool,
    required_tests: tuple[str, ...] | list[str] = (),
    *,
    previous_patch: str | None = None,
) -> bool:
    """Populate the attempt trace and return whether it repeated a failed patch."""
    try:
        patch_prompt = json.dumps(context)
        trace.prompt_sha256.append(hashlib.sha256(patch_prompt.encode()).hexdigest())
        patch_reply = client.generate(
            EDIT_INSTRUCTIONS if structured_edits else PATCH_INSTRUCTIONS,
            patch_prompt, EDIT_SCHEMA if structured_edits else PATCH_SCHEMA,
            seed=seed, temperature=temperature,
        )
        trace.model = patch_reply.model
        trace.truncated = trace.truncated or patch_reply.truncated
        for key, value in patch_reply.usage.items():
            trace.usage[key] = trace.usage.get(key, 0) + value
        try:
            if patch_reply.truncated:
                raise ValueError("Model patch was truncated")
            if patch_reply.invalid_output_reason:
                trace.invalid_output_reason = patch_reply.invalid_output_reason
                raise ValueError(f"Model patch rejected: {trace.invalid_output_reason}")
            trace.patch = (_edit_patch(repo, trace.inspected_files, patch_reply.text)
                           if structured_edits else _patch(patch_reply.text))
        except UnicodeError:
            raise
        except ValueError:
            trace.invalid_model_output = True
            raise
        if trace.patch == previous_patch:
            trace.status = "ok"
            trace.decision = "revise"
            return True
        graph = build_repository_graph(repo)
        diff = analyze_diff(graph, trace.patch)
        impact = predict_impact(graph, diff)
        selected = {str(test["nodeid"]) for test in impact.candidate_tests}
        for nodeid in required_tests:
            if nodeid not in selected:
                impact.candidate_tests.append({"nodeid": nodeid, "reason": "prior candidate failure"})
        validation = validate_selected(repo, diff.patches, impact, run_tests)
        trace.impact = impact.to_dict()
        trace.validation = validation.to_dict()
        trace.status = "ok"
        trace.decision = _decision(validation)
    except EmptyModelReplyError as exc:
        for key, value in exc.usage.items():
            trace.usage[key] = trace.usage.get(key, 0) + value
        trace.model_error_details = exc.details
        trace.truncated = exc.details["done_reason"] == "length"
        trace.invalid_model_output = exc.details["done_reason"] == "stop"
        trace.error = str(exc)
    except (OSError, UnicodeError, ValueError) as exc:
        trace.error = str(exc)[:1000]
    finally:
        trace.finished_at = datetime.now(timezone.utc).isoformat()
    return False


@dataclass(slots=True)
class AgentLoopTrace:
    attempts: list[AgentTrace]
    stop_reason: str
    schema_version: int = 1
    method_version: str = "counterfact-repair-v0.2"

    @property
    def status(self) -> str:
        return self.attempts[-1].status

    @property
    def decision(self) -> str:
        return self.attempts[-1].decision

    def to_dict(self) -> dict[str, object]:
        usage: dict[str, int] = {}
        for attempt in self.attempts:
            for key, value in attempt.usage.items():
                usage[key] = usage.get(key, 0) + value
        return {**asdict(self), "status": self.status, "decision": self.decision, "usage": usage}


def _repair_loop(
    repo: Path, client: ModelClient, trace: AgentTrace,
    context: dict[str, object], seed: int, temperature: float, structured_edits: bool,
) -> AgentLoopTrace:
    _candidate(repo, client, trace, context, True, seed, temperature, structured_edits)
    return _repair_candidate(repo, client, trace, context, seed, temperature, structured_edits)


def _repair_candidate(
    repo: Path, client: ModelClient, trace: AgentTrace,
    context: dict[str, object], seed: int, temperature: float, structured_edits: bool,
) -> AgentLoopTrace:
    if trace.decision != "revise":
        return AgentLoopTrace([trace], trace.decision)
    validation = trace.validation
    failures = "\n".join(validation["observed_failures"])[:2000]
    output_tail = str(validation["output"])[-3000:]
    feedback = (
        f"Failing tests:\n{failures}\n\nTest output:\n{output_tail}"
        f"\n\nPrevious candidate diff:\n{trace.patch}"
    )[:8000]
    response = "set of edits" if structured_edits else "replacement diff"
    repair_context = {
        **context,
        "repair_feedback": feedback,
        "repair_instruction": (
            "Use the failing assertion's expected and actual behavior to identify the smallest change "
            "that fixes the mismatch. Do not repeat the previous candidate. "
            f"Return a complete {response} against the original repository and preserve the recorded obligation."
        ),
    }
    started = datetime.now(timezone.utc).isoformat()
    repair = replace(trace, started_at=started, finished_at=started, status="error",
                     usage={}, prompt_sha256=[], patch=None, impact=None,
                     validation=None, decision="error", error=None, truncated=False,
                     invalid_model_output=False, invalid_output_reason=None, model_error_details=None)
    duplicate = _candidate(
        repo, client, repair, repair_context, True, seed, temperature, structured_edits,
        validation["observed_failures"], previous_patch=trace.patch,
    )
    reason = "attempt_limit" if repair.decision == "revise" else repair.decision
    return AgentLoopTrace([trace, repair], "duplicate_candidate" if duplicate else reason)


def append_trace(path: Path, trace: AgentTrace | AgentLoopTrace) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(trace.to_dict(), sort_keys=True) + "\n")
