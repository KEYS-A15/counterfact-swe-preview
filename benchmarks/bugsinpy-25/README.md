# BugsInPy-25 external-validation corpus

This frozen corpus keeps all ten held-out pilot cases and adds fifteen cases from Black, Cookiecutter, HTTPie, The Fuck, Tornado, tqdm, and youtube-dl. None of its eleven projects occurs in the History-100 development corpus.

The additions were selected before predictor execution. Eligible projects avoided an in-place native build of the project itself or a heavyweight machine-learning runtime and fit the phase's execution budget. Cases were then taken in ascending bug-ID order, round-robin across projects; Black bug 3 fills the final slot. `exclusions.csv` records the projects left outside this phase. Later environment failures must be reported, not replaced.

Prepare the ignored source worktrees and regenerate the checked-in manifest, index, and production-only reverse patches from the official BugsInPy revision recorded below:

```shell
git clone https://github.com/soarsmu/BugsInPy.git /path/to/BugsInPy
git -C /path/to/BugsInPy checkout 11c5f1eea954a42132cfd06bf257766a7963e0fd
uv run python scripts/build_bugsinpy_pilot.py --bugsinpy /path/to/BugsInPy --corpus bugsinpy-25
```

Run the frozen policy on Linux or WSL:

```shell
uv run counterfact benchmark --manifest benchmarks/bugsinpy-25/all.toml --predictor testmon-static --trials 3 --seed 0 --output results/bugsinpy-25-testmon-static-runtime-trials.jsonl
uv run counterfact summarize results/bugsinpy-25-testmon-static-runtime-trials.jsonl
```

The importer keeps each fixed revision and its regression tests, then creates a reverse patch containing only changed production Python files. Environments use Python 3.8: the pilot already declares it, while the twelve additions that declare unavailable Python 3.6 or 3.7 runtimes record a compatibility override in `selection.csv`. Historical dependencies remain pinned except `coverage`, which pytest-testmon owns, plus the existing resolver exclusions. A compatible pytest/testmon pair is selected from the declared pytest version. Cookiecutter disables its coverage-only pytest defaults so collection remains machine-readable. The importer materializes Black's generated version module because benchmark copies omit Git metadata. Black, HTTPie, and tqdm bug 2 use their exact regression nodes because their full historical test files have unrelated environment or order-dependent failures.
