"""Pytest node IDs and test-symbol discovery."""

from __future__ import annotations

from .symbols import Symbol


def pytest_nodeid(symbol: Symbol) -> str:
    return f"{symbol.path}::{symbol.qualname.replace('.', '::')}"
