# cachetools expired-overwrite regression

- Repository: [`tkem/cachetools`](https://github.com/tkem/cachetools)
- Fixed revision: `fcbb0de97fc09de646d2e210def765d07dee66e8`
- Candidate: production-only reversal of the `TLRUCache` expired-overwrite fix
- Environment: Windows, CPython 3.11.9, one local run

The candidate removes the fixed eviction path for an already-expired replacement value. The historical regression test remains and observes that the stale value is incorrectly retained.

This case exposed two general analyzer issues: `src/`-layout packages were named with a spurious `src.` prefix, and helper mixin methods were emitted as runnable pytest nodes. Normalizing source-root module names and restricting test symbols to collectable classes produced a valid selection with no unknown node IDs.

| Metric | Result |
|---|---:|
| Collected tests | 291 |
| Selected tests | 67 |
| Observed failing tests | 1 |
| Failure recall | 100% |
| Failure precision | 1.49% |
| Test reduction | 77.0% |
| Missed failures | 0 |
| Analysis time | 0.10 s |
| Selected/full runtime ratio | 100.2% |

The production-only patch gives the changed-test-file baseline no files to select, so that baseline misses the failure. The selected run was not faster because uv environment creation and package installation dominated both runs; this is a useful negative result for the cost question. Timing is illustrative rather than a cross-platform performance claim.
