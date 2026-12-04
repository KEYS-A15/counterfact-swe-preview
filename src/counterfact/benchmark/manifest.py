"""Load and validate benchmark manifests without third-party dependencies."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    id: str
    repository: Path
    diff: Path
    test_command: tuple[str, ...]
    collect_command: tuple[str, ...]
    setup_commands: tuple[tuple[str, ...], ...]
    timeout_seconds: int
    revision: str | None = None


@dataclass(frozen=True, slots=True)
class BenchmarkManifest:
    path: Path
    version: int
    cases: tuple[BenchmarkCase, ...]


def _command(value: object, field: str, case_id: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise ValueError(f"Case {case_id!r} field {field!r} must be a non-empty array of strings")
    return tuple(value)


def _resolve_file(base: Path, value: object, field: str, case_id: str, directory: bool) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Case {case_id!r} field {field!r} must be a path string")
    path = (base / value).resolve() if not Path(value).is_absolute() else Path(value).resolve()
    exists = path.is_dir() if directory else path.is_file()
    if not exists:
        kind = "directory" if directory else "file"
        raise ValueError(f"Case {case_id!r} {field} {kind} does not exist: {path}")
    return path


def load_manifest(path: Path) -> BenchmarkManifest:
    path = path.resolve()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Invalid benchmark TOML: {exc}") from exc
    version = data.get("version")
    if version != 1:
        raise ValueError(f"Unsupported benchmark manifest version: {version!r}")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("Benchmark manifest must contain at least one [[cases]] entry")
    cases: list[BenchmarkCase] = []
    seen: set[str] = set()
    for raw in raw_cases:
        if not isinstance(raw, dict):
            raise ValueError("Each benchmark case must be a TOML table")
        case_id = raw.get("id")
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("Each benchmark case requires a non-empty id")
        if case_id in seen:
            raise ValueError(f"Duplicate benchmark case id: {case_id}")
        seen.add(case_id)
        test_command = _command(raw.get("test_command"), "test_command", case_id)
        collect_raw = raw.get("collect_command", [*test_command, "--collect-only"])
        collect_command = _command(collect_raw, "collect_command", case_id)
        setup_raw = raw.get("setup_commands", [])
        if not isinstance(setup_raw, list):
            raise ValueError(f"Case {case_id!r} field 'setup_commands' must be an array of commands")
        setup_commands = tuple(_command(command, "setup_commands", case_id) for command in setup_raw)
        timeout = raw.get("timeout_seconds", 120)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError(f"Case {case_id!r} timeout_seconds must be a positive integer")
        revision = raw.get("revision")
        if revision is not None and (not isinstance(revision, str) or not revision):
            raise ValueError(f"Case {case_id!r} revision must be a non-empty string")
        cases.append(BenchmarkCase(
            id=case_id,
            repository=_resolve_file(path.parent, raw.get("repository"), "repository", case_id, True),
            diff=_resolve_file(path.parent, raw.get("diff"), "diff", case_id, False),
            test_command=test_command,
            collect_command=collect_command,
            setup_commands=setup_commands,
            timeout_seconds=timeout,
            revision=revision,
        ))
    return BenchmarkManifest(path, version, tuple(cases))
