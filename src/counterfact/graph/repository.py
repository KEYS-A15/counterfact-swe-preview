"""Typed repository graph and Python file discovery."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .symbols import Symbol


SKIP_DIRS = {".git", ".venv", ".uv-cache", "venv", "__pycache__", ".tox", ".mypy_cache", ".pytest_cache", "build", "dist"}


@dataclass(frozen=True, slots=True)
class Edge:
    dependent: str
    dependency: str
    kind: str


@dataclass(slots=True)
class RepositoryGraph:
    root: Path
    symbols: dict[str, Symbol] = field(default_factory=dict)
    edges: set[Edge] = field(default_factory=set)
    module_files: dict[str, str] = field(default_factory=dict)
    imports: dict[str, set[str]] = field(default_factory=dict)
    unresolved_calls: int = 0
    resolved_calls: int = 0
    diagnostics: list[str] = field(default_factory=list)

    def add_edge(self, dependent: str, dependency: str, kind: str) -> None:
        if dependent in self.symbols and dependency in self.symbols and dependent != dependency:
            self.edges.add(Edge(dependent, dependency, kind))

    def direct_dependents(self, symbol_id: str) -> list[Edge]:
        return sorted((e for e in self.edges if e.dependency == symbol_id),
                      key=lambda e: (e.dependent, e.kind))

    def symbols_in_file(self, path: str) -> list[Symbol]:
        return [s for s in self.symbols.values() if s.path == path]


def discover_python_files(root: Path) -> list[Path]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f"Repository is not a directory: {root}")
    return sorted(p for p in root.rglob("*.py") if p.is_file() and not p.is_symlink()
                  and not any(part in SKIP_DIRS for part in p.relative_to(root).parts))
