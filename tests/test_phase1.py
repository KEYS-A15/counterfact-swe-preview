from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from counterfact.benchmark.runner import _affected_module_tests
from counterfact.diff.analyzer import analyze_diff, apply_to_text, parse_unified_diff
from counterfact.graph.builder import build_repository_graph
from counterfact.graph.symbols import extract_symbols
from counterfact.impact.predictor import predict_impact
from counterfact.impact.llm import OUTPUT_SCHEMA, POLICY_SCHEMA, _score, predict_impact_llm
from counterfact.model import ModelReply
from counterfact.validation.runner import validate_selected


PROJECT = Path(__file__).resolve().parents[1]
EXAMPLE = PROJECT / "examples" / "sample_repo"
PATCH = PROJECT / "examples" / "discount-regression.patch"


def analysis():
    graph = build_repository_graph(EXAMPLE)
    diff = analyze_diff(graph, PATCH.read_text(encoding="utf-8"))
    return graph, diff, predict_impact(graph, diff)


def test_symbol_extraction_marks_tests_and_methods() -> None:
    source = "class Cart:\n    def total(self):\n        return 1\n"
    _, symbols = extract_symbols("pkg/cart.py", source)
    assert {s.id: s.kind for s in symbols}["pkg.cart:Cart.total"] == "method"
    _, src_symbols = extract_symbols("src/pkg/cart.py", source)
    assert "pkg.cart:Cart.total" in {s.id for s in src_symbols}
    _, test_symbols = extract_symbols("tests/test_cart.py", "def test_cart():\n    assert True\n")
    assert test_symbols[1].is_test
    _, class_tests = extract_symbols(
        "tests/test_classes.py",
        "class HelperMixin:\n    def test_helper(self): pass\n\n"
        "class TestVisible:\n    def test_visible(self): pass\n",
    )
    marked = {symbol.qualname for symbol in class_tests if symbol.is_test}
    assert marked == {"TestVisible.test_visible"}


def test_repository_graph_import_and_call_edges() -> None:
    graph = build_repository_graph(EXAMPLE)
    assert "shop.pricing:discounted_total" in graph.symbols
    assert "shop.service:checkout_total" in graph.symbols
    assert any(e.dependency == "shop.pricing:discounted_total" and
               e.dependent == "shop.service:checkout_total" and e.kind == "call" for e in graph.edges)
    assert "shop.pricing" in graph.imports["shop/service.py"]


def test_diff_maps_changed_function_without_writing_source() -> None:
    original = (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8")
    graph, diff, _ = analysis()
    assert [s.id for s in diff.changed_symbols] == ["shop.pricing:discounted_total"]
    assert diff.changed_files == ["shop/pricing.py"]
    assert (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8") == original
    assert "return subtotal + discount" in apply_to_text(original, diff.patches[0])


def test_transitive_impact_and_test_selection() -> None:
    _, _, report = analysis()
    affected = {s["id"] for s in report.affected_symbols}
    assert "shop.service:checkout_total" in affected
    assert "shop.report:receipt_line" in affected
    tests = {t["nodeid"] for t in report.candidate_tests}
    assert "tests/test_pricing.py::test_discounted_total" in tests
    assert "tests/test_service.py::test_checkout_total" in tests
    assert "tests/test_report.py::test_receipt_line" in tests
    assert "tests/test_inventory.py::test_available" not in tests
    assert 0 <= report.risk_score <= 1
    assert 0 <= report.uncertainty <= 1


def test_module_fallback_does_not_fan_out_through_reexports(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "core.py").write_text("def changed():\n    return 1\n", encoding="utf-8")
    (tmp_path / "pkg" / "wrapper.py").write_text("from pkg.core import changed\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_wrapper.py").write_text(
        "import pkg.wrapper\n\ndef test_unrelated():\n    assert True\n", encoding="utf-8",
    )
    graph = build_repository_graph(tmp_path)
    diff = analyze_diff(graph, "--- a/pkg/core.py\n+++ b/pkg/core.py\n@@ -1,2 +1,2 @@\n def changed():\n-    return 1\n+    return 2\n")

    assert predict_impact(graph, diff).candidate_tests
    precise = predict_impact(graph, diff, direct_module_fallback=True)
    assert precise.candidate_tests == []
    assert _affected_module_tests(graph, precise) == ["tests/test_wrapper.py::test_unrelated"]


def test_cli_json_and_readable_report() -> None:
    command = [sys.executable, "-m", "counterfact.cli", "analyze", "--repo", str(EXAMPLE), "--diff", str(PATCH)]
    readable = subprocess.run(command, cwd=PROJECT, text=True, capture_output=True, check=True)
    assert "COUNTERFACT-SWE impact report" in readable.stdout
    machine = subprocess.run([*command, "--json"], cwd=PROJECT, text=True, capture_output=True, check=True)
    payload = json.loads(machine.stdout)
    assert payload["changed_symbols"][0]["id"] == "shop.pricing:discounted_total"
    assert len(payload["candidate_tests"]) >= 3


def test_validation_runs_selected_tests_in_copy() -> None:
    original = (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8")
    _, diff, report = analysis()
    result = validate_selected(EXAMPLE, diff.patches, report, run_tests=True)
    assert result.executed
    assert result.return_code == 1
    assert len(result.observed_failures) == 3
    assert set(result.confirmed_impacted_tests) == set(result.selected_tests)
    assert not result.selected_without_observed_failure
    assert (EXAMPLE / "shop" / "pricing.py").read_text(encoding="utf-8") == original


def test_invalid_context_is_rejected() -> None:
    patch = PATCH.read_text(encoding="utf-8").replace("subtotal - discount", "subtotal * discount")
    graph = build_repository_graph(EXAMPLE)
    with pytest.raises(ValueError, match="context does not match"):
        analyze_diff(graph, patch)


def test_malformed_hunk_is_rejected() -> None:
    patch = PATCH.read_text(encoding="utf-8").replace("@@ -3,3 +3,3 @@", "@@ -3,4 +3,3 @@")
    with pytest.raises(ValueError, match="count mismatch"):
        parse_unified_diff(patch)


def test_diff_maps_class_definition_and_new_function(tmp_path: Path) -> None:
    (tmp_path / "cart.py").write_text("class Cart:\n    def total(self):\n        return 1\n", encoding="utf-8")
    graph = build_repository_graph(tmp_path)
    class_patch = """--- a/cart.py
+++ b/cart.py
@@ -1,3 +1,3 @@
-class Cart:
+class Cart(object):
     def total(self):
         return 1
"""
    changed_class = analyze_diff(graph, class_patch)
    assert [s.id for s in changed_class.changed_symbols] == ["cart:Cart"]
    new_function_patch = """--- a/cart.py
+++ b/cart.py
@@ -3,0 +4,3 @@
+
+def extra():
+    return 2
"""
    added = analyze_diff(graph, new_function_patch)
    assert "cart:extra" in {s.id for s in added.changed_symbols}


def test_calls_resolve_through_package_star_reexports(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    tests = tmp_path / "tests"
    package.mkdir()
    tests.mkdir()
    (package / "core.py").write_text("def work():\n    return 1\n", encoding="utf-8")
    (package / "__init__.py").write_text("from .core import *\n", encoding="utf-8")
    (tests / "test_core.py").write_text(
        "import pkg as p\n\ndef test_work():\n    assert p.work() == 1\n", encoding="utf-8"
    )

    graph = build_repository_graph(tmp_path)
    assert any(
        edge.dependent == "tests.test_core:test_work"
        and edge.dependency == "pkg.core:work"
        and edge.kind == "call"
        for edge in graph.edges
    )


def test_llm_predictor_uses_structured_response() -> None:
    graph, diff, static = analysis()
    prediction = {
            "candidate_tests": [{
                "nodeid": "tests/test_pricing.py::test_discounted_total",
                "reason": "Directly exercises the changed calculation.",
            }],
            "risk_score": 0.8,
            "uncertainty": 0.2,
            "explanations": ["The arithmetic behavior changes."],
            "recommended_action": "run_selected_tests",
    }

    class FakeModel:
        identity = {"provider": "test-provider", "model": "requested-model"}

        def __init__(self) -> None:
            self.calls = []

        def generate(self, instructions, prompt, schema, *, seed=0, temperature=0.0):
            self.calls.append({
                "instructions": instructions, "prompt": json.loads(prompt), "schema": schema,
                "seed": seed, "temperature": temperature,
            })
            payload = dict(prediction)
            if schema == POLICY_SCHEMA:
                payload.pop("candidate_tests")
            return ModelReply(
                json.dumps(payload), "resolved-test-model",
                {"input_tokens": 100, "output_tokens": 25, "total_tokens": 125},
            )

    fake = FakeModel()

    report = predict_impact_llm(
        graph,
        diff,
        PATCH.read_text(encoding="utf-8"),
        "requested-model",
        "openrouter",
        client=fake,
    )
    assert report.predictor == "llm"
    assert report.provider == "test-provider"
    assert report.model == "resolved-test-model"
    assert report.usage == {"input_tokens": 100, "output_tokens": 25, "total_tokens": 125}
    assert report.inference == {}
    assert report.candidate_tests[0]["selection"] == "llm"
    assert fake.calls[0]["schema"] == OUTPUT_SCHEMA
    assert "static_baseline" not in fake.calls[0]["prompt"]
    hybrid = predict_impact_llm(
        graph, diff, PATCH.read_text(encoding="utf-8"), "requested-model", "openrouter",
        include_baseline=True, client=fake,
    )
    assert hybrid.predictor == "hybrid"
    assert fake.calls[1]["schema"] == POLICY_SCHEMA
    assert "static_evidence" in fake.calls[1]["prompt"]
    assert "test_inventory" not in fake.calls[1]["prompt"]
    assert hybrid.inference == {}
    assert {item["nodeid"] for item in hybrid.candidate_tests} == {
        item["nodeid"] for item in static.candidate_tests
    }


def test_llm_score_rejects_out_of_range_value() -> None:
    with pytest.raises(ValueError, match="outside 0..1"):
        _score({"risk_score": 3}, "risk_score")
