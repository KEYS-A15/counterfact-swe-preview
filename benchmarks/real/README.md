# Real-repository pilot

## more-itertools: falsy custom exceptions

The first case pins [`more-itertools`](https://github.com/more-itertools/more-itertools) at commit `def2dabea858b6ecb84ee0c52e6e07929f2c409c`. That commit fixed `one()` and `only()` incorrectly discarding falsy caller-supplied exceptions and added focused regression tests.

The checked-in candidate patch reverses only the two production-function changes. The fixed tests remain in place, producing an intentional historical regression with observable full-suite failures.

Prepare the ignored checkout:

```shell
git clone --filter=blob:none https://github.com/more-itertools/more-itertools.git benchmarks/worktrees/more-itertools
git -C benchmarks/worktrees/more-itertools checkout --detach def2dabea858b6ecb84ee0c52e6e07929f2c409c
```

Run the case:

```shell
uv run counterfact benchmark --manifest benchmarks/real/more-itertools-falsy-exception.toml --output results/more-itertools-falsy-exception.jsonl
```

The manifest verifies both the pinned `HEAD` and a clean checkout before running. The repository checkout and machine-specific JSONL result are ignored; the manifest and candidate patch are versioned.

The first run exposed missing package re-export resolution and selected no tests. After resolving calls through `from module import *`, the predictor selected 12 of 753 tests and recovered all four observed failures. See the [single-case result](../results/more-itertools-falsy-exception.md).

## boltons: exact byte-unit boundaries

The second case pins [`boltons`](https://github.com/mahmoud/boltons) at commit `766b5547392fe8d54c1e000098499dc556bb5cb7`. That commit fixed `bytes2human()` at exact powers of 1024 and added a focused regression test.

The candidate patch reverses only the comparison in production code. The unchanged predictor selects 23 of 433 tests and recovers the one observed failure. See the [result](../results/boltons-bytes2human-boundary.md).

Prepare the ignored checkout:

```shell
git clone --filter=blob:none https://github.com/mahmoud/boltons.git benchmarks/worktrees/boltons
git -C benchmarks/worktrees/boltons checkout --detach 766b5547392fe8d54c1e000098499dc556bb5cb7
```

Run the case:

```shell
uv run counterfact benchmark --manifest benchmarks/real/boltons-bytes2human-boundary.toml --output results/boltons-bytes2human-boundary.jsonl
```

## cachetools: expired TLRU replacement

The third case pins [`cachetools`](https://github.com/tkem/cachetools) at merge commit `fcbb0de97fc09de646d2e210def765d07dee66e8`. That commit fixed `TLRUCache` retaining a stale value when its replacement was already expired and added a focused regression test.

The candidate patch reverses only the production fix. After general `src/`-layout and test-discovery corrections, the predictor selects 67 of 291 tests and recovers the one observed failure. See the [result](../results/cachetools-expired-overwrite.md).

Prepare the ignored checkout:

```shell
git clone --filter=blob:none https://github.com/tkem/cachetools.git benchmarks/worktrees/cachetools
git -C benchmarks/worktrees/cachetools checkout --detach fcbb0de97fc09de646d2e210def765d07dee66e8
```

Run the case:

```shell
uv run counterfact benchmark --manifest benchmarks/real/cachetools-expired-overwrite.toml --output results/cachetools-expired-overwrite.jsonl
```

## boltons: double-s singularization

The fourth case pins `boltons` at commit `1e61524a798ea73632029a013a7686036d5c126f`. That commit stopped `singularize()` from corrupting already-singular words ending in `ss` and added a focused regression test.

The candidate patch reverses only the production guard. The unchanged predictor selects 26 of 445 tests and recovers the one observed failure. See the [result](../results/boltons-singularize-double-s.md).

Reuse the ignored `boltons` checkout and select the pinned revision:

```shell
git -C benchmarks/worktrees/boltons fetch origin 1e61524a798ea73632029a013a7686036d5c126f
git -C benchmarks/worktrees/boltons checkout --detach 1e61524a798ea73632029a013a7686036d5c126f
```

Run the case:

```shell
uv run counterfact benchmark --manifest benchmarks/real/boltons-singularize-double-s.toml --output results/boltons-singularize-double-s.jsonl
```

## more-itertools: negative `sliced` size

The fifth case pins `more-itertools` at commit `958990e22c4ab6daf434d89cf2b86d7a4a7a9e3c`. That commit made `sliced()` reject negative sizes instead of silently returning incorrect data and added a focused regression test.

The candidate patch reverses only the production guard. The predictor uses direct call edges to select 6 of 730 tests and recovers the one observed failure. See the [result](../results/more-itertools-negative-sliced.md).

Reuse the ignored `more-itertools` checkout and select the pinned revision:

```shell
git -C benchmarks/worktrees/more-itertools fetch origin 958990e22c4ab6daf434d89cf2b86d7a4a7a9e3c
git -C benchmarks/worktrees/more-itertools checkout --detach 958990e22c4ab6daf434d89cf2b86d7a4a7a9e3c
```

Run the case:

```shell
uv run counterfact benchmark --manifest benchmarks/real/more-itertools-negative-sliced.toml --output results/more-itertools-negative-sliced.jsonl
```
