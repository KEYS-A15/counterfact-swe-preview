"""Run selected tests against a patched temporary copy."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from counterfact.diff.analyzer import FilePatch, apply_to_text
from counterfact.graph.repository import SKIP_DIRS
from counterfact.impact.schema import ImpactReport


@dataclass(slots=True)
class ValidationResult:
    executed: bool
    selected_tests: list[str]
    return_code: int | None
    observed_failures: list[str]
    confirmed_impacted_tests: list[str]
    selected_without_observed_failure: list[str]
    output: str
    note: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _safe_destination(root: Path, path: str) -> Path:
    target = (root / path).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f"Patch path escapes temporary copy: {path}")
    return target


def copy_repository(source: Path, destination: Path) -> None:
    """Copy a repository without caches, environments, VCS data, or symlinks."""
    def ignore(directory: str, names: list[str]) -> set[str]:
        return {name for name in names if name in SKIP_DIRS or (Path(directory) / name).is_symlink()}

    shutil.copytree(source, destination, ignore=ignore)


def apply_patches(root: Path, patches: list[FilePatch]) -> None:
    """Apply already parsed patches inside an isolated repository copy."""
    for patch in patches:
        old_file = _safe_destination(root, patch.old_path) if patch.old_path else None
        new_file = _safe_destination(root, patch.new_path) if patch.new_path else None
        source = old_file.read_text(encoding="utf-8") if old_file else ""
        updated = apply_to_text(source, patch)
        if old_file and (new_file is None or old_file != new_file):
            old_file.unlink()
        if new_file:
            new_file.parent.mkdir(parents=True, exist_ok=True)
            new_file.write_text(updated, encoding="utf-8")


def validate_selected(repo: Path, patches: list[FilePatch], impact: ImpactReport,
                      run_tests: bool = False, timeout_seconds: int = 120) -> ValidationResult:
    selected = [str(test["nodeid"]) for test in impact.candidate_tests]
    if not run_tests:
        return ValidationResult(False, selected, None, [], [], [], "", "Dry run: pass --run-tests to execute in a temporary copy.")
    if not selected:
        return ValidationResult(False, selected, None, [], [], [], "", "No candidate tests were found.")
    with tempfile.TemporaryDirectory(prefix="counterfact-") as temporary:
        copy = Path(temporary) / "repo"
        copy_repository(repo, copy)
        apply_patches(copy, patches)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(copy) + os.pathsep + env.get("PYTHONPATH", "")
        try:
            result = subprocess.run([sys.executable, "-m", "pytest", "-q", *selected], cwd=copy,
                                    env=env, capture_output=True, text=True, timeout=timeout_seconds, check=False)
            output = result.stdout + result.stderr
            failures = sorted(set(re.findall(r"^(?:FAILED|ERROR)\s+(\S+)", output, re.MULTILINE)))
            note = "Observed results cover selected tests only; full-suite recall is not measured."
            matched = sorted(set(failures) & set(selected))
            without_failure = sorted(set(selected) - set(failures)) if result.returncode in (0, 1) else []
            return ValidationResult(True, selected, result.returncode, failures, matched, without_failure, output, note)
        except subprocess.TimeoutExpired as exc:
            output = (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return ValidationResult(True, selected, None, [], [], [], output, f"Selected tests timed out after {timeout_seconds}s.")
