"""Make benchmarked pytest tests reproducible across isolated runs."""

import os
import random

import pytest


SEED = os.environ["COUNTERFACT_BENCHMARK_SEED"]
random.seed(SEED)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    random.seed(f"{SEED}:{item.nodeid}")
