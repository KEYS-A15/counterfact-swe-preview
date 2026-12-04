# more-itertools negative `sliced` size regression

- Repository: [`more-itertools/more-itertools`](https://github.com/more-itertools/more-itertools)
- Fixed revision: `958990e22c4ab6daf434d89cf2b86d7a4a7a9e3c`
- Candidate: production-only reversal of the negative-size validation guard
- Environment: Windows, CPython 3.11.9, one local run

The candidate removes the fixed guard, so `sliced('ABCDEFG', -1)` silently yields incorrect data instead of raising `ValueError`. The historical regression test remains and observes the missing exception.

The predictor resolves six test methods directly through static call edges to `more_itertools.more:sliced`; no module fallback is needed.

| Metric | Result |
|---|---:|
| Collected tests | 730 |
| Selected tests | 6 |
| Observed failing tests | 1 |
| Failure recall | 100% |
| Failure precision | 16.7% |
| Test reduction | 99.2% |
| Missed failures | 0 |
| Analysis time | 0.30 s |
| Selected/full runtime ratio | 5.1% |

The production-only patch gives the changed-test-file baseline no files to select, so that baseline misses the failure. Timing is illustrative rather than a cross-platform performance claim.
