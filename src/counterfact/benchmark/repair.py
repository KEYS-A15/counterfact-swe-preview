"""Score saved agent candidates with external checks and no model calls."""

import json
import tempfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

from counterfact.diff.analyzer import parse_unified_diff

from .runner import _prepared_copy, _run


def _score(repo: Path, tests: Path, patch: str | None, timeout: int) -> dict:
    if not patch:
        return {"status": "missing_candidate"}
    with tempfile.TemporaryDirectory(prefix="counterfact-eval-") as directory:
        root = Path(directory)
        try:
            patches = parse_unified_diff(patch)
            candidate = _prepared_copy(repo, patches, root, "candidate")
        except (OSError, ValueError) as exc:
            return {"status": "invalid_candidate", "detail": str(exc)}
        # Compile full changed modules to catch errors that parsing an isolated block can miss.
        for path in {item.new_path for item in patches if item.new_path and item.new_path.endswith(".py")}:
            try:
                compile((candidate / path).read_bytes(), path, "exec", dont_inherit=True)
            except (SyntaxError, ValueError) as exc:
                return {"status": "invalid_candidate", "detail": str(exc)}
            except OSError as exc:
                return {"status": "evaluation_error", "detail": str(exc)}
        xml = root / "checks.xml"
        config = root / "pytest.ini"
        config.touch()
        result = _run(
            ("{python}", "-m", "pytest", "-q", "-c", str(config),
             "--noconftest", "--import-mode=importlib", "--junitxml", str(xml), str(tests)),
            candidate, timeout, seed=0,
            environment={"PYTEST_ADDOPTS": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                         "PYTHONDONTWRITEBYTECODE": "1"},
        )
        try:
            cases = ElementTree.parse(xml).findall(".//testcase")
        except (OSError, ElementTree.ParseError):
            cases = []
        status = "evaluation_error"
        if result.return_code == 0 and cases and all(case.find("skipped") is None for case in cases):
            status = "pass"
        elif result.return_code == 1 and any(case.find("failure") is not None for case in cases):
            status = "fail"
        return {"status": status, "oracle": result.to_dict()}


def _seconds(attempt: dict) -> float | None:
    if not attempt.get("started_at") or not attempt.get("finished_at"):
        return None
    return (datetime.fromisoformat(attempt["finished_at"])
            - datetime.fromisoformat(attempt["started_at"])).total_seconds()


def evaluate_repair(traces: Path, repo: Path, tests: Path, timeout: int = 120) -> dict:
    repo, tests = repo.resolve(), tests.resolve()
    if not repo.is_dir() or not tests.is_file() or tests.is_relative_to(repo):
        raise ValueError("Provide a repository and an independent pytest file outside it")
    if timeout <= 0:
        raise ValueError("Timeout must be positive")

    rows = []
    for line_number, line in enumerate(traces.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        trace = json.loads(line)
        attempts = trace.get("attempts") if isinstance(trace, dict) else None
        if (not isinstance(attempts, list) or trace.get("schema_version") != 1
                or not 1 <= len(attempts) <= 2 or any(not isinstance(item, dict) for item in attempts)):
            raise ValueError(f"Line {line_number}: expected a repair trace with one or two attempts")
        for attempt in attempts:
            if attempt.get("patch") is not None and not isinstance(attempt["patch"], str):
                raise ValueError(f"Line {line_number}: candidate patch must be text or null")
        first = _score(repo, tests, attempts[0].get("patch"), timeout)
        repaired = len(attempts) == 2
        final = _score(repo, tests, attempts[1].get("patch"), timeout) if repaired else first
        rows.append({
            "line": line_number,
            "issue": attempts[0].get("issue"),
            "provider": attempts[0].get("provider"),
            "model": attempts[0].get("model"),
            "first": first,
            "final": final,
            "repair_attempted": repaired,
            "first_tokens": attempts[0].get("usage", {}).get("total_tokens"),
            "first_seconds": _seconds(attempts[0]),
            "repair_tokens": attempts[1].get("usage", {}).get("total_tokens") if repaired else 0,
            "repair_seconds": _seconds(attempts[1]) if repaired else 0,
        })
    if not rows:
        raise ValueError("No repair traces found")
    pairs = [(row["first"]["status"], row["final"]["status"]) for row in rows]
    return {
        "runs": len(rows),
        "repairs": sum(row["repair_attempted"] for row in rows),
        "first_passes": sum(first == "pass" for first, _ in pairs),
        "final_passes": sum(final == "pass" for _, final in pairs),
        "gains": sum(first in {"fail", "invalid_candidate", "missing_candidate"} and final == "pass"
                     for first, final in pairs),
        "regressions": sum(first == "pass" and final in {"fail", "invalid_candidate", "missing_candidate"}
                           for first, final in pairs),
        "unscored_pairs": sum("evaluation_error" in pair for pair in pairs),
        "rows": rows,
    }
