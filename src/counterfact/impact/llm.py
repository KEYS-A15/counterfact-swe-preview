"""LLM-backed impact predictor using the static graph as compact context."""

from __future__ import annotations

import json
import time

from counterfact.diff.analyzer import DiffAnalysis
from counterfact.graph.repository import RepositoryGraph
from counterfact.graph.tests import pytest_nodeid
from counterfact.model import ModelClient, ProviderModel

from .predictor import predict_impact
from .schema import ImpactReport


OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "candidate_tests": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"nodeid": {"type": "string"}, "reason": {"type": "string"}},
                "required": ["nodeid", "reason"],
                "additionalProperties": False,
            },
        },
        "risk_score": {"type": "number", "minimum": 0, "maximum": 1},
        "uncertainty": {"type": "number", "minimum": 0, "maximum": 1},
        "explanations": {"type": "array", "items": {"type": "string"}},
        "recommended_action": {
            "type": "string",
            "enum": ["run_selected_tests", "run_full_suite", "inspect_more_code"],
        },
    },
    "required": ["candidate_tests", "risk_score", "uncertainty", "explanations", "recommended_action"],
    "additionalProperties": False,
}

POLICY_SCHEMA = {
    "type": "object",
    "properties": {
        "risk_score": {"type": "number", "minimum": 0, "maximum": 1},
        "uncertainty": {"type": "number", "minimum": 0, "maximum": 1},
        "explanations": {"type": "array", "items": {"type": "string"}},
        "recommended_action": {"type": "string", "enum": ["run_selected_tests", "run_full_suite"]},
    },
    "required": ["risk_score", "uncertainty", "explanations", "recommended_action"],
    "additionalProperties": False,
}

def _changed_source(graph: RepositoryGraph, diff: DiffAnalysis) -> dict[str, str]:
    snippets: dict[str, str] = {}
    for symbol in diff.changed_symbols:
        path = graph.root / symbol.path
        if path.is_file():
            lines = path.read_text(encoding="utf-8").splitlines()
            snippets[symbol.id] = "\n".join(lines[symbol.start_line - 1:symbol.end_line])[:6000]
    return snippets


def _instructions(schema: dict[str, object]) -> str:
    if schema == POLICY_SCHEMA:
        return (
            "Decide whether the Python-generated test selection is safe enough to run or whether to run the full suite. "
            "Prefer failure recall over test reduction. Return risk_score and uncertainty as numbers from 0 to 1."
        )
    return (
        "Predict which pytest tests a proposed Python patch can affect before execution. "
        "Use only nodeids in the supplied test inventory. Prefer recall over test reduction. "
        "Return risk_score and uncertainty as numbers from 0 to 1."
    )


def _score(prediction: dict[str, object], name: str) -> float:
    try:
        value = float(prediction[name])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"LLM returned invalid {name}") from exc
    if not 0 <= value <= 1:
        raise ValueError(f"LLM returned {name} outside 0..1: {value}")
    return value


def predict_impact_llm(
    graph: RepositoryGraph,
    diff: DiffAnalysis,
    diff_text: str,
    model: str,
    provider: str = "openai",
    include_baseline: bool = False,
    seed: int = 0,
    temperature: float = 0.0,
    client: ModelClient | None = None,
) -> ImpactReport:
    if not 0 <= temperature <= 2:
        raise ValueError("temperature must be between 0 and 2")
    client = client or ProviderModel(provider, model)
    baseline = predict_impact(graph, diff)
    if include_baseline:
        context: dict[str, object] = {
            "diff": diff_text,
            "changed_source": _changed_source(graph, diff),
            "static_evidence": {
                "affected_symbols": [
                    {key: item[key] for key in ("id", "distance", "reason")} for item in baseline.affected_symbols
                ],
                "candidate_tests": [item["nodeid"] for item in baseline.candidate_tests],
                "risk_score": baseline.risk_score,
                "uncertainty": baseline.uncertainty,
                "diagnostics": baseline.diagnostics,
            },
        }
        schema = POLICY_SCHEMA
    else:
        test_inventory = sorted(pytest_nodeid(symbol) for symbol in graph.symbols.values() if symbol.is_test)
        context = {
            "diff": diff_text,
            "changed_source": _changed_source(graph, diff),
            "test_inventory": test_inventory,
        }
        schema = OUTPUT_SCHEMA
    prompt = json.dumps(context)
    started = time.perf_counter()
    reply = client.generate(
        _instructions(schema), prompt, schema, seed=seed, temperature=temperature,
    )
    latency_ms = round((time.perf_counter() - started) * 1000)
    try:
        prediction = json.loads(reply.text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"LLM returned invalid JSON: {reply.text[:200]!r}") from exc
    if not include_baseline:
        known_tests = set(test_inventory)
        unknown = [item["nodeid"] for item in prediction["candidate_tests"] if item["nodeid"] not in known_tests]
        if unknown:
            raise ValueError(f"LLM returned unknown test nodeid: {unknown[0]}")
        baseline.candidate_tests = [
            {"nodeid": item["nodeid"], "reason": item["reason"], "distance": None, "selection": "llm"}
            for item in prediction["candidate_tests"]
        ]
    baseline.risk_score = _score(prediction, "risk_score")
    baseline.uncertainty = _score(prediction, "uncertainty")
    baseline.explanations = list(prediction["explanations"])
    baseline.recommended_action = str(prediction["recommended_action"])
    baseline.predictor = "hybrid" if include_baseline else "llm"
    actual_provider = str(client.identity["provider"])
    baseline.provider = actual_provider
    baseline.model = reply.model
    baseline.usage = dict(reply.usage)
    baseline.latency_ms = latency_ms
    if actual_provider == "ollama":
        baseline.inference = {"seed": seed, "temperature": temperature}
    return baseline
