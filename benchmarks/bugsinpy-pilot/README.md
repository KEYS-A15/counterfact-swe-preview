# BugsInPy held-out pilot

This frozen pilot contains ten BugsInPy bugs from FastAPI, Luigi, PySnooper, and Sanic. None of these projects appears in the 100-case development corpus. Do not tune predictor behavior against these cases. Environment-validation exclusions and replacements are recorded in `exclusions.csv` before the evaluation run.

Prepare the ignored source worktrees and regenerate the checked-in manifest, index, and production-only reverse patches from an official BugsInPy checkout:

```shell
uv run python scripts/build_bugsinpy_pilot.py --bugsinpy /path/to/BugsInPy
```

The importer checks out each fixed revision, retains its regression tests, and creates a reverse patch containing only changed production Python files. Cases run the regression targets declared by BugsInPy, narrowed only when unrelated failures prevent clean dependency tracing. It removes editable self-installs and resolver-incompatible package entries; the frozen selection records missing test-only dependencies. Test environments use the historical Python and pytest versions declared by BugsInPy, with a compatible pytest-testmon release, and are resolved by `uv`.

Run the frozen predictor without changing its policy:

```shell
uv run counterfact benchmark --manifest benchmarks/bugsinpy-pilot/all.toml --predictor testmon-static --trials 3 --seed 0 --output results/bugsinpy-pilot-testmon-static.jsonl
uv run counterfact summarize results/bugsinpy-pilot-testmon-static.jsonl
```

Run this corpus on Linux or WSL. Native Windows results are invalid because Luigi cases invoke POSIX shell commands and Sanic's historical socket tests depend on POSIX address reuse; historical packages may also require Linux build libraries.
