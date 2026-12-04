# 100-case history corpus

This corpus contains 100 validated regressions from `boltons` (22), `cachetools` (28), `humanize` (23), and `more-itertools` (27). Every case pins a non-merge commit from 2020 or later that changed both production Python code and Python tests. Its patch reverses only the production change, leaving the fixed regression tests in place.

Clone the four ignored source repositories before running the manifest:

```shell
git clone --filter=blob:none https://github.com/mahmoud/boltons.git benchmarks/worktrees/boltons
git clone --filter=blob:none https://github.com/tkem/cachetools.git benchmarks/worktrees/cachetools
git clone --filter=blob:none https://github.com/python-humanize/humanize.git benchmarks/worktrees/humanize
git clone --filter=blob:none https://github.com/more-itertools/more-itertools.git benchmarks/worktrees/more-itertools
```

Run the deterministic baseline first:

```shell
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor static --output results/history-100-static.jsonl
```

The final set was selected round-robin by repository from 189 candidates. Admission required successful collection and selected/full execution, at least one observed full-suite failure, and completion within 300 seconds. September 2026 Windows validation admitted 115 candidates; two runs of the first balanced 100 observed 301 and 302 failures across suites of 117–856 tests. The one-failure variation is retained as a flakiness signal.

The static baseline selected 9.4% of tests on average and recovered every observed failure in 56 cases. Its mean failure recall was 0.605, with 172 missed failures. These results are a useful lower baseline, not a successful final policy.

`index.csv` records the commit subject and changed production/test files. Maintainers can mine a fresh candidate pool with `uv run python scripts/build_history_benchmark.py`; ordinary benchmark runs use the checked-in manifest and patches directly.

