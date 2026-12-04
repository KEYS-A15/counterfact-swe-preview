# Benchmark manifests

A benchmark manifest is versioned TOML. Paths may be absolute or relative to the manifest file.

```toml
version = 1

[[cases]]
id = "unique-case-id"
repository = "path/to/base-revision"
revision = "optional-git-revision"
diff = "candidate.patch"
setup_commands = [["{python}", "-m", "pip", "install", "-e", ".[test]"]]
test_command = ["{python}", "-m", "pytest", "-q"]
collect_command = ["{python}", "-m", "pytest", "--collect-only", "-q"]
timeout_seconds = 120
```

`repository`, `diff`, and `test_command` are required. `revision` reads that commit from the local Git checkout into an isolated snapshot before analysis. `collect_command` defaults to the test command followed by `--collect-only`. Setup commands run separately in the collection, selected-test, and full-suite copies.

`{python}` expands to the interpreter running COUNTERFACT-SWE. `{repo}` expands to the isolated repository copy. Arguments are executed directly without shell expansion.

The runner deliberately requires a local repository checkout in schema version 1. Dataset acquisition and historically accurate environment construction belong outside the measured analysis path. A later executor may add immutable container images or declarative checkout support without changing result records.

Run only trusted manifests and repositories. Filesystem copies protect the source checkout from patch writes; they are not security sandboxes.
