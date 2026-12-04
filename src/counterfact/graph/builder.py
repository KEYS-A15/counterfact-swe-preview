"""Build a static graph for a Python repository."""

from __future__ import annotations

import ast
from pathlib import Path

from .calls import OwnCalls
from .imports import imported_module
from .repository import RepositoryGraph, discover_python_files
from .symbols import Symbol, extract_symbols


def _resolve_name(name: str, current: str, aliases: dict[str, str], exports: dict[str, dict[str, str]],
                  graph: RepositoryGraph,
                  owner: Symbol | None = None) -> str | None:
    parts = name.split(".")
    if parts[0] in {"self", "cls"} and owner and "." in owner.qualname:
        parent = owner.qualname.rpartition(".")[0]
        candidate = f"{current}:{parent}.{'.'.join(parts[1:])}"
        return candidate if candidate in graph.symbols else None
    if parts[0] in aliases:
        target = aliases[parts[0]]
        if target in graph.symbols and len(parts) == 1:
            return target
        if target.endswith(":<module>"):
            module = target.split(":", 1)[0]
            imported_name = ".".join(parts[1:])
            candidate = f"{module}:{imported_name}"
            if candidate in graph.symbols:
                return candidate
            if imported_name in exports.get(module, {}):
                return exports[module][imported_name]
    candidate = f"{current}:{name}"
    if candidate in graph.symbols:
        return candidate
    if name in exports.get(current, {}):
        return exports[current][name]
    for cut in range(len(parts) - 1, 0, -1):
        module = ".".join(parts[:cut])
        symbol = ".".join(parts[cut:])
        candidate = f"{module}:{symbol}"
        if candidate in graph.symbols:
            return candidate
    return None


def build_repository_graph(root: Path) -> RepositoryGraph:
    root = root.resolve()
    graph = RepositoryGraph(root)
    parsed: dict[str, ast.Module] = {}
    for file in discover_python_files(root):
        rel = file.relative_to(root).as_posix()
        try:
            tree, symbols = extract_symbols(rel, file.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeError) as exc:
            graph.diagnostics.append(f"Skipped {rel}: {exc}")
            continue
        parsed[rel] = tree
        for symbol in symbols:
            graph.symbols[symbol.id] = symbol
            if symbol.kind == "module":
                graph.module_files[symbol.module] = rel
        graph.imports[rel] = set()

    exports: dict[str, dict[str, str]] = {}
    for symbol in graph.symbols.values():
        if symbol.kind != "module" and "." not in symbol.qualname and not symbol.qualname.startswith("_"):
            exports.setdefault(symbol.module, {})[symbol.qualname] = symbol.id
    for rel, tree in parsed.items():
        current = next(s.module for s in graph.symbols_in_file(rel) if s.kind == "module")
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            base = imported_module(current, rel.endswith("/__init__.py"), node)
            for item in node.names:
                if item.name == "*":
                    exports.setdefault(current, {}).update(exports.get(base, {}))
                    continue
                target = f"{base}:{item.name}"
                if target not in graph.symbols:
                    target = exports.get(base, {}).get(item.name, "")
                if target:
                    exports.setdefault(current, {})[item.asname or item.name] = target

    for rel, tree in parsed.items():
        current = next(s.module for s in graph.symbols_in_file(rel) if s.kind == "module")
        module_id = f"{current}:<module>"
        aliases: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for item in node.names:
                    full = item.name
                    local = item.asname or full.split(".")[0]
                    target_module = full if item.asname else full.split(".")[0]
                    target = f"{target_module}:<module>"
                    if target in graph.symbols:
                        aliases[local] = target
                    if full in graph.module_files:
                        graph.imports[rel].add(full)
                        graph.add_edge(module_id, f"{full}:<module>", "import")
                    elif target in graph.symbols:
                        graph.imports[rel].add(target_module)
                        graph.add_edge(module_id, target, "import")
            elif isinstance(node, ast.ImportFrom):
                base = imported_module(current, rel.endswith("/__init__.py"), node)
                if base in graph.module_files:
                    graph.imports[rel].add(base)
                    graph.add_edge(module_id, f"{base}:<module>", "import")
                for item in node.names:
                    if item.name == "*":
                        continue
                    local = item.asname or item.name
                    symbol_id = f"{base}:{item.name}"
                    submodule_id = f"{base}.{item.name}:<module>"
                    target = symbol_id if symbol_id in graph.symbols else exports.get(base, {}).get(item.name, submodule_id)
                    if target in graph.symbols:
                        aliases[local] = target
                        graph.add_edge(module_id, target, "import")
                        graph.imports[rel].add(target.split(":", 1)[0])

        file_symbols = graph.symbols_in_file(rel)
        for symbol in file_symbols:
            if symbol.kind == "method":
                parent = symbol.qualname.rpartition(".")[0]
                graph.add_edge(symbol.id, f"{current}:{parent}", "member")
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            candidates = [s for s in file_symbols if s.start_line == node.lineno and s.qualname.split(".")[-1] == node.name
                          and (s.kind == kind or (kind == "function" and s.kind == "method"))]
            if not candidates:
                continue
            owner = min(candidates, key=lambda s: s.end_line - s.start_line)
            if isinstance(node, ast.ClassDef):
                for base in node.bases:
                    if isinstance(base, (ast.Name, ast.Attribute)):
                        from .calls import dotted_name
                        name = dotted_name(base)
                        target = _resolve_name(name or "", current, aliases, exports, graph, owner)
                        if target:
                            graph.add_edge(owner.id, target, "inherit")
                continue
            for name in OwnCalls(node).names:
                target = _resolve_name(name, current, aliases, exports, graph, owner)
                if target:
                    graph.add_edge(owner.id, target, "call")
                    graph.resolved_calls += 1
                else:
                    graph.unresolved_calls += 1
    return graph
