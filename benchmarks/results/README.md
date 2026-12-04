# Real-repository results

| Case | Collected | Selected | Test reduction | Observed failures | Failure recall | Failure precision |
|---|---:|---:|---:|---:|---:|---:|
| [`more-itertools` falsy exceptions](more-itertools-falsy-exception.md) | 753 | 12 | 98.4% | 4 | 100% | 33.3% |
| [`boltons` byte boundary](boltons-bytes2human-boundary.md) | 433 | 23 | 94.7% | 1 | 100% | 4.35% |
| [`cachetools` expired overwrite](cachetools-expired-overwrite.md) | 291 | 67 | 77.0% | 1 | 100% | 1.49% |
| [`boltons` double-s singularization](boltons-singularize-double-s.md) | 445 | 26 | 94.2% | 1 | 100% | 3.85% |
| [`more-itertools` negative sliced size](more-itertools-negative-sliced.md) | 730 | 6 | 99.2% | 1 | 100% | 16.7% |

These are five pinned historical regressions measured once on Windows with CPython 3.11. They demonstrate reproducible cases and observed-failure capture, not general effectiveness. Runtime measurements remain in the individual case reports because they are machine-specific.

## Exploratory predictor comparison

| Predictor | Selection recall | Policy recall | Policy test reduction | Model tokens | Model latency |
|---|---:|---:|---:|---:|---:|
| Static | 100% | 100% | 94.9% | 0 | 0 s |
| LLM-only | 75.0% | 87.5% | 43.8% | 36,253 | 540.0 s |
| Full-context hybrid | 100% | 100% | 94.9% | 44,660 | 682.6 s |
| Python-guided hybrid | 100% | 100% | 43.1% | 8,067 | 151.6 s |

Policy metrics apply the recommended action: a full-suite escalation has 0% reduction and uses the full-suite failures. These are single local GPT-OSS 20B runs on five cases, so they establish reproducibility and motivate a larger study rather than supporting general effectiveness claims.
