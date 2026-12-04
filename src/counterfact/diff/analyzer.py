"""Parse unified diffs, apply them in memory, and identify changed symbols."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from counterfact.graph.repository import RepositoryGraph
from counterfact.graph.symbols import Symbol, extract_symbols


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass(slots=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FilePatch:
    old_path: str | None
    new_path: str | None
    hunks: list[Hunk] = field(default_factory=list)

    def changed_lines(self) -> tuple[set[int], set[int]]:
        old_lines: set[int] = set()
        new_lines: set[int] = set()
        for hunk in self.hunks:
            old, new = hunk.old_start, hunk.new_start
            for line in hunk.lines:
                if line.startswith(" "):
                    old += 1
                    new += 1
                elif line.startswith("-"):
                    old_lines.add(old)
                    old += 1
                elif line.startswith("+"):
                    new_lines.add(new)
                    new += 1
        return old_lines, new_lines


@dataclass(slots=True)
class DiffAnalysis:
    patches: list[FilePatch]
    changed_symbols: list[Symbol]
    changed_files: list[str]
    diagnostics: list[str]


def _path(header: str) -> str | None:
    raw = header.split("\t", 1)[0].strip()
    if raw == "/dev/null":
        return None
    if raw.startswith(("a/", "b/")):
        raw = raw[2:]
    path = PurePosixPath(raw)
    if path.is_absolute() or not raw or any(part in {"..", ""} for part in path.parts) or ":" in raw or "\\" in raw:
        raise ValueError(f"Unsafe patch path: {raw}")
    return path.as_posix()


def parse_unified_diff(text: str) -> list[FilePatch]:
    patches: list[FilePatch] = []
    current: FilePatch | None = None
    hunk: Hunk | None = None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- "):
            if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
                raise ValueError("Malformed unified diff: missing +++ header")
            current = FilePatch(_path(line[4:]), _path(lines[i + 1][4:]))
            patches.append(current)
            hunk = None
            i += 2
            continue
        match = HUNK_RE.match(line)
        if match:
            if current is None:
                raise ValueError("Hunk appears before file header")
            hunk = Hunk(int(match[1]), int(match[2] or 1), int(match[3]), int(match[4] or 1))
            current.hunks.append(hunk)
        elif hunk is not None:
            if line.startswith((" ", "+", "-")):
                hunk.lines.append(line)
            elif line.startswith("\\ No newline at end of file"):
                pass
            elif line.startswith("diff --git "):
                hunk = None
            elif line:
                raise ValueError(f"Unexpected line in hunk: {line}")
        i += 1
    if not patches or any(not p.hunks for p in patches):
        raise ValueError("Diff contains no file hunks")
    for patch in patches:
        for h in patch.hunks:
            old = sum(line[0] in {" ", "-"} for line in h.lines)
            new = sum(line[0] in {" ", "+"} for line in h.lines)
            if (old, new) != (h.old_count, h.new_count):
                raise ValueError(f"Hunk line count mismatch for {patch.new_path or patch.old_path}")
    return patches


def apply_to_text(source: str, patch: FilePatch) -> str:
    original = source.splitlines()
    output: list[str] = []
    cursor = 0
    for hunk in patch.hunks:
        start = hunk.old_start - 1 if hunk.old_count else hunk.old_start
        if start < cursor or start > len(original):
            raise ValueError(f"Hunk location does not match {patch.old_path}")
        output.extend(original[cursor:start])
        cursor = start
        for line in hunk.lines:
            marker, content = line[0], line[1:]
            if marker in {" ", "-"}:
                if cursor >= len(original) or original[cursor] != content:
                    raise ValueError(f"Patch context does not match {patch.old_path} at line {cursor + 1}")
                cursor += 1
            if marker in {" ", "+"}:
                output.append(content)
    output.extend(original[cursor:])
    return "\n".join(output) + ("\n" if output and (source.endswith("\n") or patch.new_path is not None) else "")


def _enclosing(symbols: list[Symbol], line: int) -> Symbol | None:
    matches = [s for s in symbols if s.start_line <= line <= s.end_line]
    return min(matches, key=lambda s: (s.end_line - s.start_line, s.kind == "module")) if matches else None


def analyze_diff(graph: RepositoryGraph, diff_text: str) -> DiffAnalysis:
    patches = parse_unified_diff(diff_text)
    changed: dict[str, Symbol] = {}
    files: set[str] = set()
    diagnostics: list[str] = []
    for patch in patches:
        old_path, new_path = patch.old_path, patch.new_path
        path = new_path or old_path
        if path is None:
            raise ValueError("Patch has neither old nor new path")
        files.add(path)
        old_symbols = graph.symbols_in_file(old_path) if old_path else []
        source = ""
        if old_path:
            source_file = graph.root / old_path
            if not source_file.is_file():
                raise ValueError(f"Patch source file does not exist: {old_path}")
            source = source_file.read_text(encoding="utf-8")
        updated = apply_to_text(source, patch)
        new_symbols: list[Symbol] = []
        if new_path and new_path.endswith(".py"):
            try:
                _, new_symbols = extract_symbols(new_path, updated)
            except SyntaxError as exc:
                diagnostics.append(f"Patched {new_path} does not parse: {exc}")
        old_lines, new_lines = patch.changed_lines()
        for line in old_lines:
            symbol = _enclosing(old_symbols, line)
            if symbol:
                changed[symbol.id] = symbol
        for line in new_lines:
            symbol = _enclosing(new_symbols, line)
            if symbol:
                changed[symbol.id] = symbol
        if not old_lines and not new_lines:
            diagnostics.append(f"No changed lines in {path}")
        if not path.endswith(".py"):
            diagnostics.append(f"Non-Python change in {path} is tracked by file only")
    return DiffAnalysis(patches, sorted(changed.values(), key=lambda s: s.id), sorted(files), diagnostics)
