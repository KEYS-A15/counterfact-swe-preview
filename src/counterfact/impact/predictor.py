"""Reverse-dependency baseline for patch impact and test selection."""

from __future__ import annotations

from collections import deque

from counterfact.diff.analyzer import DiffAnalysis
from counterfact.graph.repository import RepositoryGraph
from counterfact.graph.tests import pytest_nodeid
from counterfact.planner.policy import recommend_action

from .schema import ImpactReport


def predict_impact(
    graph: RepositoryGraph, diff: DiffAnalysis, direct_module_fallback: bool = False,
) -> ImpactReport:
    changed_ids = {s.id for s in diff.changed_symbols}
    distances: dict[str, int] = {symbol_id: 0 for symbol_id in changed_ids}
    reasons: dict[str, str] = {}
    queue = deque(sorted(changed_ids))
    while queue:
        dependency = queue.popleft()
        for edge in graph.direct_dependents(dependency):
            distance = distances[dependency] + 1
            if edge.dependent not in distances or distance < distances[edge.dependent]:
                distances[edge.dependent] = distance
                reasons[edge.dependent] = f"{edge.kind} dependency on {dependency}"
                queue.append(edge.dependent)

    affected = []
    for symbol_id in sorted(distances, key=lambda key: (distances[key], key)):
        if symbol_id in changed_ids or symbol_id not in graph.symbols:
            continue
        symbol = graph.symbols[symbol_id]
        affected.append({**symbol.to_dict(), "distance": distances[symbol_id], "reason": reasons[symbol_id]})

    impacted_modules = {s.module for s in diff.changed_symbols}
    if not direct_module_fallback:
        impacted_modules.update(graph.symbols[sid].module for sid in distances if sid in graph.symbols)
    tests: list[dict[str, object]] = []
    for symbol in sorted(graph.symbols.values(), key=lambda s: s.id):
        if not symbol.is_test:
            continue
        if symbol.id in distances:
            tests.append({"nodeid": pytest_nodeid(symbol), "reason": reasons.get(symbol.id, "changed test"),
                          "distance": distances[symbol.id], "selection": "graph"})
        elif graph.imports.get(symbol.path, set()) & impacted_modules:
            modules = sorted(graph.imports[symbol.path] & impacted_modules)
            tests.append({"nodeid": pytest_nodeid(symbol), "reason": f"test file imports impacted module {modules[0]}",
                          "distance": None, "selection": "module_fallback"})

    prod_affected = sum(1 for item in affected if not item["is_test"] and item["kind"] != "module")
    risk = min(1.0, round(0.10 + 0.10 * len(diff.changed_files) + 0.09 * prod_affected +
                          0.035 * len(tests), 3)) if diff.changed_files else 0.0
    total_calls = graph.resolved_calls + graph.unresolved_calls
    unresolved_ratio = graph.unresolved_calls / total_calls if total_calls else 0.0
    unmapped = sum(1 for s in diff.changed_symbols if s.id not in graph.symbols)
    uncertainty = min(1.0, round(0.20 + 0.35 * unresolved_ratio + 0.15 * bool(diff.diagnostics) +
                                 0.15 * bool(unmapped) + 0.15 * (not tests), 3))
    explanations = [
        f"Mapped {len(diff.changed_symbols)} changed symbol(s) across {len(diff.changed_files)} file(s).",
        f"Reached {len(affected)} dependent symbol(s) through static import, call, class-member, or inheritance edges.",
        f"Recommended {len(tests)} pytest node(s); module-fallback selections are broader than call-based selections.",
        "Risk and uncertainty are deterministic heuristics, not calibrated probabilities.",
    ]
    diagnostics = [*graph.diagnostics, *diff.diagnostics]
    return ImpactReport(
        changed_symbols=[s.to_dict() for s in diff.changed_symbols], affected_symbols=affected,
        candidate_tests=tests, risk_score=risk, uncertainty=uncertainty, explanations=explanations,
        changed_files=diff.changed_files, diagnostics=diagnostics,
        recommended_action=recommend_action(len(tests), uncertainty, len(diagnostics)),
    )
