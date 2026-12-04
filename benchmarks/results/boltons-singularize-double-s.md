# boltons `singularize` double-s regression

- Repository: [`mahmoud/boltons`](https://github.com/mahmoud/boltons)
- Fixed revision: `1e61524a798ea73632029a013a7686036d5c126f`
- Candidate: production-only reversal of the double-`s` singular-word guard
- Environment: Windows, CPython 3.11.9, one local run

The candidate removes the fixed guard, causing already-singular words such as `glass` and `boss` to lose their final `s`. The historical regression test remains and observes `glass` becoming `glas`.

The unchanged predictor mapped `boltons.strutils:singularize` and selected tests through its module-import fallback.

| Metric | Result |
|---|---:|
| Collected tests | 445 |
| Selected tests | 26 |
| Observed failing tests | 1 |
| Failure recall | 100% |
| Failure precision | 3.85% |
| Test reduction | 94.2% |
| Missed failures | 0 |
| Analysis time | 0.31 s |
| Selected/full runtime ratio | 18.6% |

The production-only patch gives the changed-test-file baseline no files to select, so that baseline misses the failure. Timing is illustrative rather than a cross-platform performance claim.
