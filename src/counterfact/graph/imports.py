"""Local import resolution helpers."""

from __future__ import annotations

import ast


def imported_module(current_module: str, is_package: bool, node: ast.ImportFrom) -> str:
    if not node.level:
        return node.module or ""
    package = current_module if is_package else current_module.rpartition(".")[0]
    parts = package.split(".") if package else []
    keep = max(0, len(parts) - node.level + 1)
    return ".".join([*parts[:keep], *([node.module] if node.module else [])])
