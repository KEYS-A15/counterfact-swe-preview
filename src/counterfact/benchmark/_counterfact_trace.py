"""Record which pytest tests enter configured Python functions."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Optional

import pytest


CONFIG = json.loads(Path(os.environ["COUNTERFACT_TRACE_CONFIG"]).read_text(encoding="utf-8"))
OUTPUT = Path(os.environ["COUNTERFACT_TRACE_OUTPUT"])
TARGETS = {
    os.path.normcase(str(Path(path).resolve())): targets
    for path, targets in CONFIG.items()
}
HITS: dict[str, set[str]] = {}
CODE_TARGETS: dict[object, tuple[str, ...]] = {}
CURRENT_TEST: Optional[str] = None


def _trace(frame, event, _arg):
    if event == "call" and CURRENT_TEST:
        code = frame.f_code
        matched = CODE_TARGETS.get(code)
        if matched is None:
            path = os.path.normcase(os.path.realpath(code.co_filename))
            matched = tuple(
                target["id"] for target in TARGETS.get(path, [])
                if target["start_line"] <= code.co_firstlineno <= target["end_line"]
            )
            CODE_TARGETS[code] = matched
        if matched:
            HITS.setdefault(CURRENT_TEST, set()).update(matched)
    return _trace


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item):
    global CURRENT_TEST
    CURRENT_TEST = item.nodeid
    previous = sys.gettrace()
    # shortcut: trace the pytest thread only, add worker tracing when corpus evidence requires it.
    sys.settrace(_trace)
    try:
        yield
    finally:
        sys.settrace(previous)
        CURRENT_TEST = None


def pytest_sessionfinish() -> None:
    OUTPUT.write_text(
        json.dumps({nodeid: sorted(symbols) for nodeid, symbols in sorted(HITS.items())}),
        encoding="utf-8",
    )
