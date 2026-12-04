# more-itertools falsy-exception regression

- Repository: `more-itertools/more-itertools`
- Fixed revision: `def2dabea858b6ecb84ee0c52e6e07929f2c409c`
- Candidate: production-only reversal of the `one()` and `only()` fix
- Environment: Windows, CPython 3.11.9, one local run

The first run mapped both changed functions but recommended no tests. Tests call the package-level re-exports (`more_itertools.one` and `more_itertools.only`), while the graph only knew the definitions in `more_itertools.more`.

A focused graph change resolves calls through explicit and star-import package re-exports. Rerunning the unchanged case produced:

| Metric | Before | After |
|---|---:|---:|
| Collected tests | 753 | 753 |
| Selected tests | 0 | 12 |
| Observed failing tests | 4 | 4 |
| Failure recall | 0% | 100% |
| Failure precision | — | 33.3% |
| Test reduction | 100% | 98.4% |
| Missed failures | 4 | 0 |
| Analysis time | — | 0.31 s |
| Selected/full runtime ratio | — | 7.7% |

The timing is illustrative, not a cross-platform performance claim. The research result is the recovered failure recall on a pinned real project, plus a concrete static-analysis failure mode discovered by the benchmark.
