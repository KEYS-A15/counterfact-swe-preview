"""Deterministic action recommendation, isolated from prediction."""

from __future__ import annotations


def recommend_action(candidate_tests: int, uncertainty: float, diagnostics: int) -> str:
    if diagnostics or uncertainty >= 0.75:
        return "inspect_more_code"
    if candidate_tests:
        return "run_selected_tests"
    return "inspect_more_code"
