"""Import a frozen BugsInPy selection into COUNTERFACT-SWE."""

from __future__ import annotations

import argparse
import csv
import json
import re
import shlex
import subprocess
from pathlib import Path


ASSIGNMENT = re.compile(r'^\s*([A-Za-z_]\w*)\s*=\s*"([^"]*)"')
TEST_PATH = re.compile(r"(^|/)(tests?|test_[^/]*)($|/)|(^|/)test[^/]*\.py$", re.IGNORECASE)


def info(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if match := ASSIGNMENT.match(line):
            values[match.group(1)] = match.group(2)
    return values


def requirements(case: Path, extra: str = "", project: str = "", python: str = "3.8") -> list[str]:
    raw = (case / "requirements.txt").read_bytes()
    text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    lines = [line.strip() for line in text.splitlines()]
    lines = ["pytest==5.4.3" if re.fullmatch(r"pytest==5\.\d+\.\d+", line) else line for line in lines]
    kept = [line for line in lines if line and not line.startswith(
        ("#", "-e ", "pkg-resources==", "requests-async==", "h11==")
    )]
    setup = case / "setup.sh"
    if setup.is_file():
        for line in setup.read_text(encoding="utf-8").splitlines():
            parts = shlex.split(line.strip(), posix=True)
            if len(parts) >= 3 and parts[0] in {"pip", "pip3"} and parts[1] == "install":
                kept.extend(part for part in parts[2:] if not part.startswith(("-", ".")))
    kept.extend(part for part in extra.split(";") if part)
    if not any(re.match(r"pytest(?:[<>=!~]|$)", item, re.IGNORECASE) for item in kept):
        kept.append(
            "pytest==5.4.3"
            if tuple(map(int, python.split("."))) < (3, 8)
            else "pytest==8.3.4"
        )
    excluded = (
        rf"(?:coverage|pywin32|unittest|{re.escape(project)})(?:\[|[<>=!~;\s]|$)"
        if project else r"(?:coverage|pywin32|unittest)(?:[<>=!~;\s]|$)"
    )
    return list(dict.fromkeys(item for item in kept if not re.match(excluded, item, re.IGNORECASE)))


def git(repository: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git {' '.join(args)} failed")
    return result.stdout


def clone(url: str, destination: Path) -> None:
    if (destination / ".git").exists():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        ["git", "clone", "--filter=blob:none", url, str(destination)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"git clone failed: {url}")


def quoted(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bugsinpy", required=True, type=Path, help="Official BugsInPy checkout")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--selection", type=Path)
    parser.add_argument(
        "--corpus", choices=("bugsinpy-pilot", "bugsinpy-25"), default="bugsinpy-pilot"
    )
    args = parser.parse_args()
    root = args.root.resolve()
    source = args.bugsinpy.resolve()
    output = root / "benchmarks" / args.corpus
    selection = (args.selection or output / "selection.csv").resolve()
    worktrees = root / "benchmarks" / "worktrees" / "bugsinpy"
    patches = output / "patches"
    patches.mkdir(parents=True, exist_ok=True)
    tables = ["version = 1", ""]
    index = []

    with selection.open(encoding="utf-8", newline="") as handle:
        selected = list(csv.DictReader(handle))
    expected_count = 10 if args.corpus == "bugsinpy-pilot" else 25
    unique_cases = {(row["project"], row["bug_id"]) for row in selected}
    if len(selected) != expected_count or len(unique_cases) != expected_count:
        raise ValueError(f"{args.corpus} selection must contain {expected_count} unique cases")
    expected_patches = {f"bugsinpy-{row['project'].lower()}-{row['bug_id']}" for row in selected}
    for path in patches.glob("bugsinpy-*.patch"):
        if path.stem not in expected_patches:
            path.unlink()

    for row in selected:
        project, bug_id = row["project"], row["bug_id"]
        case_source = source / "projects" / project / "bugs" / bug_id
        metadata = info(case_source / "bug.info")
        project_metadata = info(source / "projects" / project / "project.info")
        buggy, fixed = metadata["buggy_commit_id"], metadata["fixed_commit_id"]
        case_id = f"bugsinpy-{project.lower()}-{bug_id}"
        repository = worktrees / "repos" / project
        case_worktree = worktrees / "cases" / case_id
        clone(project_metadata["github_url"], repository)
        for revision in (buggy, fixed):
            try:
                git(repository, "cat-file", "-e", f"{revision}^{{commit}}")
            except RuntimeError:
                git(repository, "fetch", "origin", revision)
        if case_worktree.exists():
            if git(case_worktree, "rev-parse", "HEAD").strip() != fixed:
                raise RuntimeError(f"existing worktree is not at {fixed}: {case_worktree}")
        else:
            case_worktree.parent.mkdir(parents=True, exist_ok=True)
            git(repository, "worktree", "add", "--detach", str(case_worktree), fixed)

        parents = git(repository, "rev-list", "--parents", "-n", "1", fixed).split()[1:]
        fix_base = buggy if buggy in parents else parents[0]
        changed = git(repository, "diff", "--name-only", fix_base, fixed).splitlines()
        production = sorted(path for path in changed if path.endswith(".py") and not TEST_PATH.search(path))
        if not production:
            raise RuntimeError(f"{case_id} has no changed production Python files")
        patch_name = f"{case_id}.patch"
        patch = git(repository, "diff", "--binary", fixed, buggy, "--", *production)
        (patches / patch_name).write_text(patch, encoding="utf-8", newline="\n")
        declared_python = ".".join(metadata["python_version"].split(".")[:2])
        python = row.get("python") or declared_python
        case_requirements = requirements(
            case_source, row.get("extra_requirements", ""), project, declared_python
        )
        requirement_file = case_worktree / ".counterfact-bugsinpy-requirements.txt"
        requirement_file.write_text(
            "\n".join(case_requirements) + "\n",
            encoding="utf-8", newline="\n",
        )
        if project == "black":
            (case_worktree / "_black_version.py").write_text(
                'version = "BugsInPy"\n', encoding="utf-8", newline="\n"
            )

        test_files = tuple(shlex.split(row.get("test_target") or metadata["test_file"]))
        test_options = tuple(shlex.split(row.get("test_options", "")))
        pytest_pin = next(
            (item for item in case_requirements if item.startswith("pytest==")), ""
        )
        if pytest_pin and int(pytest_pin.split("==", 1)[1].split(".", 1)[0]) < 5:
            testmon = "pytest-testmon==0.9.19"
        elif tuple(map(int, python.split("."))) < (3, 8) or pytest_pin.startswith("pytest==5."):
            testmon = "pytest-testmon==1.3.1"
        else:
            testmon = "pytest-testmon==2.1.4"
        command = (
            "uv", "run", "--python", python, "--with", testmon, "--with-requirements",
            "{repo}/.counterfact-bugsinpy-requirements.txt",
            "python", "-m", "pytest", "-q", *test_options, *test_files,
        )
        tables.extend((
            "[[cases]]",
            f"id = {json.dumps(case_id)}",
            f"repository = {json.dumps('../worktrees/bugsinpy/cases/' + case_id)}",
            f"diff = {json.dumps('patches/' + patch_name)}",
            f"test_command = {quoted(command)}",
            f"collect_command = {quoted((*command, '--collect-only'))}",
            "timeout_seconds = 600",
            "",
        ))
        index.append((case_id, project, bug_id, python, buggy, fixed,
                      ";".join(production), " ".join(test_files)))

    (output / "all.toml").write_text("\n".join(tables), encoding="utf-8", newline="\n")
    with (output / "index.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("case_id", "project", "bug_id", "python", "buggy_revision", "fixed_revision",
                         "production_files", "test_files"))
        writer.writerows(index)
    print(f"Prepared {len(index)} BugsInPy cases in {output}")


if __name__ == "__main__":
    main()
