"""Mine history benchmark candidates from local Git checkouts."""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


KEYWORDS = re.compile(
    r"fix|bug|regress|incorrect|error|crash|edge|preserve|handle|support|allow|prevent|avoid",
    re.IGNORECASE,
)
TEST_PATH = re.compile(r"(^|/)(tests?|test_[^/]*)($|/)|(^|/)test[^/]*\.py$", re.IGNORECASE)


@dataclass(frozen=True)
class Source:
    name: str
    command: tuple[str, ...]


SOURCES = (
    Source("boltons", ("{python}", "-m", "pytest", "-q")),
    Source("cachetools", ("uv", "run", "--with-editable", ".", "--with", "pytest==8.3.4", "python", "-m", "pytest", "-q")),
    Source("humanize", ("uv", "run", "--with-editable", ".[tests]", "python", "-m", "pytest", "-q")),
    Source("more-itertools", ("{python}", "-m", "pytest", "-q")),
)


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def is_test(path: str) -> bool:
    return bool(TEST_PATH.search(path.replace("\\", "/")))


def candidates(repo: Path) -> list[tuple[str, str, list[str], list[str]]]:
    log = git(
        repo, "log", "--all", "--no-merges", "--since=2020-01-01",
        "--format=@@%H%x09%s", "--name-only",
    )
    found = []
    for block in log.split("@@")[1:]:
        lines = [line for line in block.splitlines() if line]
        revision, subject = lines[0].split("\t", 1)
        changed = lines[1:]
        tests = [path for path in changed if path.endswith(".py") and is_test(path)]
        production = [path for path in changed if path.endswith(".py") and not is_test(path)]
        if production and tests and len(production) <= 4 and len(changed) <= 8 and KEYWORDS.search(subject):
            found.append((revision, subject, production, tests))
    return found


def quoted(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def slug(subject: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", subject.lower()).strip("-")[:48].rstrip("-")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--per-repository", type=int, default=0, help="0 keeps every eligible candidate")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    worktrees = root / "benchmarks" / "worktrees"
    output = (args.output or root / "benchmarks" / "history-candidates").resolve()
    patches = output / "patches"
    patches.mkdir(parents=True, exist_ok=True)
    rows = []
    tables = ["version = 1", ""]

    for source in SOURCES:
        repo = worktrees / source.name
        available = candidates(repo)
        selected = available if args.per_repository == 0 else available[: args.per_repository]
        if args.per_repository and len(selected) != args.per_repository:
            raise RuntimeError(f"{source.name} supplied {len(selected)} eligible commits")
        for revision, subject, production, tests in selected:
            case_id = f"{source.name}-{revision[:8]}-{slug(subject)}"
            patch_name = f"{case_id}.patch"
            patch = git(repo, "diff", "--binary", revision, f"{revision}^", "--", *production)
            if not patch.strip():
                raise RuntimeError(f"empty reverse patch for {case_id}")
            (patches / patch_name).write_text(patch, encoding="utf-8", newline="\n")
            command = source.command
            tables.extend((
                "[[cases]]",
                f"id = {json.dumps(case_id)}",
                f"repository = {json.dumps('../worktrees/' + source.name)}",
                f"revision = {json.dumps(revision)}",
                f"diff = {json.dumps('patches/' + patch_name)}",
                f"test_command = {quoted(command)}",
                f"collect_command = {quoted((*command, '--collect-only'))}",
                "timeout_seconds = 300",
                "",
            ))
            rows.append((case_id, source.name, revision, f"{revision}^", subject, ";".join(production), ";".join(tests)))

    (output / "all.toml").write_text("\n".join(tables), encoding="utf-8", newline="\n")
    with (output / "index.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("case_id", "repository", "fixed_revision", "parent_revision", "subject", "production_files", "test_files"))
        writer.writerows(rows)
    print(f"Wrote {len(rows)} cases to {output}")


if __name__ == "__main__":
    main()
