"""AST symbol extraction shared by graph construction and diff mapping."""

from __future__ import annotations

import ast
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True, slots=True)
class Symbol:
    id: str
    module: str
    qualname: str
    kind: str
    path: str
    start_line: int
    end_line: int
    is_test: bool = False

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def module_name(path: str) -> str:
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if len(parts) > 1 and parts[0] == "src":
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) or "__init__"


def is_test_path(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.startswith("test_") or name.endswith("_test.py")


def extract_symbols(path: str, source: str) -> tuple[ast.Module, list[Symbol]]:
    tree = ast.parse(source, filename=path)
    module = module_name(path)
    test_file = is_test_path(path)
    lines = source.splitlines()
    symbols = [Symbol(f"{module}:<module>", module, "<module>", "module", path, 1, max(1, len(lines)))]

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.parents: list[str] = []
            self.test_classes: list[bool] = []

        def add(self, node: ast.AST, kind: str, name: str) -> None:
            qualname = ".".join([*self.parents, name])
            test = test_file and name.startswith("test_") and (
                not self.parents or (kind == "method" and self.test_classes[-1])
            )
            symbols.append(Symbol(f"{module}:{qualname}", module, qualname, kind, path,
                                  node.lineno, node.end_lineno or node.lineno, test))

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.add(node, "class", node.name)
            self.parents.append(node.name)
            self.test_classes.append(node.name.startswith("Test") or any(
                (isinstance(base, ast.Name) and base.id == "TestCase")
                or (isinstance(base, ast.Attribute) and base.attr == "TestCase")
                for base in node.bases
            ))
            self.generic_visit(node)
            self.test_classes.pop()
            self.parents.pop()

        def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            kind = "method" if self.parents and any(s.kind == "class" and s.qualname == ".".join(self.parents)
                                                     for s in symbols) else "function"
            self.add(node, kind, node.name)
            self.parents.append(node.name)
            self.generic_visit(node)
            self.parents.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

    Visitor().visit(tree)
    return tree, symbols
