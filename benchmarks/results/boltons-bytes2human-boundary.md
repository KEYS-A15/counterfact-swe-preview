# boltons `bytes2human` boundary regression

- Repository: [`mahmoud/boltons`](https://github.com/mahmoud/boltons)
- Fixed revision: `766b5547392fe8d54c1e000098499dc556bb5cb7`
- Candidate: production-only reversal of the exact-power-of-1024 boundary fix
- Environment: Windows, CPython 3.11.9, one local run

The candidate changes the fixed `<` comparison back to `<=`, so exact powers of 1024 remain in the previous unit. The historical regression test stays in place and fails with `1024B` instead of `1K`.

The unchanged predictor mapped `boltons.strutils:bytes2human` and selected tests through its module-import fallback. The test module aliases the function locally as `b2h`, so the current static call resolver does not create a direct test-to-function edge.

| Metric | Result |
|---|---:|
| Collected tests | 433 |
| Selected tests | 23 |
| Observed failing tests | 1 |
| Failure recall | 100% |
| Failure precision | 4.35% |
| Test reduction | 94.7% |
| Missed failures | 0 |
| Analysis time | 0.31 s |
| Selected/full runtime ratio | 18.1% |

The production-only patch gives the changed-test-file baseline no files to select, so that baseline misses the failure. Timing is illustrative rather than a cross-platform performance claim.
