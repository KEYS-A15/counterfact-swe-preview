# COUNTERFACT-SWE runbook

This is the operational command reference for the research preview. The root [README](../README.md) is the project overview; this document keeps setup, predictor, benchmark, and corpus commands in one place.

## Setup

Install [uv](https://docs.astral.sh/uv/) and sync the development environment:

```shell
uv sync --extra dev
```

Run the full test suite:

```shell
uv run pytest -q
```

## Analyze and validate a patch

```shell
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch --json
uv run counterfact validate --repo examples/sample_repo --diff examples/discount-regression.patch
uv run counterfact validate --repo examples/sample_repo --diff examples/discount-regression.patch --run-tests
```

`analyze` reads the existing tree and diff only. `validate` is a dry run unless `--run-tests` is supplied. Test execution happens after applying the patch to a temporary repository copy; the source repository is never patched.

### Model-backed predictors

```shell
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch --predictor llm --model YOUR_MODEL --json
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch --predictor llm --provider openrouter --model nex-agi/nex-n2.5-pro:free --json
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch --predictor llm --provider ollama --model gpt-oss:20b --json
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch --predictor hybrid --provider ollama --model gpt-oss:20b --json
```

OpenAI reads `OPENAI_API_KEY` and OpenRouter reads `OPENROUTER_API_KEY`. Ollama uses the local server and needs no key. If the connection is refused, COUNTERFACT-SWE starts `ollama serve` in the background and waits up to 15 seconds before retrying the request. Install Ollama in the environment where the command runs and make sure the requested model is available there. Do not commit credentials.

## Run one auditable agent attempt

```shell
uv run counterfact agent --repo examples/sample_repo --issue "Keep discounts subtractive" --provider ollama --model gpt-oss:20b --trace results/agent-traces.jsonl --run-tests
```

The agent first records a plan and contradiction forecast from the issue, one provenance-linked user obligation, and the Python file inventory. Only then does it read up to 24,000 characters of sorted Python source and request a unified diff. The attempt, impact report, validation result, model usage, and final decision are appended to the requested JSONL trace.

## Run benchmarks

### Optional agent repair

Add `--max-attempts 2 --run-tests` to allow one repair. It proposes a complete replacement diff against the original repository, then executes the revised selection plus the originally failing nodes. A timeout, collection failure, missing selection, or malformed reply stops the invocation.

Two-attempt mode emits one aggregate JSON object with ordered `attempts`, `stop_reason`, final `status` and `decision`, and total `usage`. First-attempt usage includes the forecast and first patch call. Second-attempt usage counts its patch call. Attempts retain timestamps, prompt hashes, candidate patches, and any validation output. Repair feedback is capped at 8,000 characters and test-output tail at 3,000 characters. A repair adds one model call and up to one selected-test run. An identical diff stops with `duplicate_candidate`, retains the paid attempt with null validation, and exits with the failure status from the unresolved candidate.

The checked-in synthetic pilot is the quickest harness check:

```shell
uv run counterfact benchmark --manifest benchmarks/pilot.toml --output results/pilot.jsonl
```

### Real-repository pilot

```shell
uv run counterfact benchmark --manifest benchmarks/real/all.toml --predictor static --output results/real-static.jsonl
uv run counterfact benchmark --manifest benchmarks/real/all.toml --predictor llm --provider ollama --model gpt-oss:20b --output results/real-ollama-llm.jsonl
uv run counterfact benchmark --manifest benchmarks/real/all.toml --predictor guided-hybrid --provider ollama --model gpt-oss:20b --trials 3 --seed 0 --temperature 0 --output results/real-guided-hybrid-trials.jsonl
```

### History-100 development corpus

Prepare the four ignored source repositories as described in the [corpus documentation](../benchmarks/history-100/README.md), then run the desired policy:

```shell
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor static --output results/history-100-static.jsonl
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor testmon --output results/history-100-testmon.jsonl
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor testmon-static --output results/history-100-testmon-static.jsonl
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor testmon-static --trials 3 --output results/history-100-testmon-static-trials.jsonl
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor guided-static --trials 3 --output results/history-100-guided-static-trials.jsonl
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor differential-static --trials 3 --output results/history-100-differential-static-trials.jsonl
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor guided-hybrid --provider ollama --model gpt-oss:20b --output results/history-100-guided-hybrid.jsonl
```

Resume the matching interrupted run without duplicating completed rows:

```shell
uv run counterfact benchmark --manifest benchmarks/history-100/all.toml --predictor guided-hybrid --provider ollama --model gpt-oss:20b --output results/history-100-guided-hybrid.jsonl --resume
```

Resume rejects result files created with a different schema, predictor, provider, model, seed, or temperature.

### BugsInPy corpora

Prepare the official BugsInPy checkout and build the ten-case pilot:

```shell
uv run python scripts/build_bugsinpy_pilot.py --bugsinpy /path/to/BugsInPy
uv run counterfact benchmark --manifest benchmarks/bugsinpy-pilot/all.toml --predictor testmon-static --trials 3 --seed 0 --output results/bugsinpy-pilot-testmon-static.jsonl
```

Build and run the frozen 25-case external corpus:

```shell
uv run python scripts/build_bugsinpy_pilot.py --bugsinpy /path/to/BugsInPy --corpus bugsinpy-25
uv run counterfact benchmark --manifest benchmarks/bugsinpy-25/all.toml --predictor testmon-static --trials 3 --seed 0 --output results/bugsinpy-25-testmon-static-runtime-trials.jsonl
```

The BugsInPy benchmark targets Linux or WSL. Revision, environment, and case-selection details are recorded in the [BugsInPy-25 documentation](../benchmarks/bugsinpy-25/README.md).

## Score saved repair attempts

Repair traces marked `counterfact-repair-v0.2` present the failing test output before the previous diff and ask the model to address the expected versus actual behavior. Compare against `v0.1` with the same tasks, local model checkpoint, and seed. Use a new output directory for each run.

Add `--structured-edits` to an agent invocation to request exact replacements in existing inspected Python files. Each file accepts one replacement and its original text must match exactly once. COUNTERFACT generates a unified diff locally and stores it in the same trace format used by the offline evaluator. Structured edits also work with the optional repair. Every repair proposes replacements against the original checkout.

The [repair development cohort](../benchmarks/repair-development/README.md) provides three fixed tasks, independent checks, and a PowerShell pilot runbook.

Save agent runs with `--max-attempts 2 --run-tests`, then replay them against independent checks:

```shell
uv run counterfact evaluate-repair results/agent-traces.jsonl --repo examples/sample_repo --tests /path/to/test_independent.py
```

Use one original checkout and one standalone pytest file per trace file. Freeze the checkout, tests, and dependencies before generating candidates. Store the tests outside the checkout and keep them out of model prompts. Replay applies each candidate to a fresh copy and runs the same checks with seed 0 and a 120-second timeout per candidate. Use trusted inputs because the copy provides filesystem isolation only.

The JSON report counts first and final passes, gains, regressions, and pairs with evaluator errors. A run with no repair carries its first score forward at zero repair cost. Missing and invalid candidates stay in the denominator. Repair tokens and seconds come from the recorded attempt, and oracle runtime appears separately. Missing usage or timestamps are reported as null. Replay uses zero model calls. Use the report for development checks before any scored study.

## Summarize saved results

```shell
uv run counterfact summarize results/history-100-testmon.jsonl results/history-100-testmon-static-precise.jsonl
```

The summary reports case and trial counts, errors, fallbacks, safe selections, macro and micro failure recall, test reduction, timing, speedup, and selection sources. Older result rows without runtime fields remain readable and report `n/a` for missing aggregates.

## Predictor behavior

| Predictor | Evidence and policy |
| --- | --- |
| `static` | AST dependency graph and diff-to-symbol mapping. |
| `llm` | Changed-symbol source, diff, and test inventory sent to a model. |
| `hybrid` | Model ranking plus every static selection. |
| `guided-static` | Static selection followed by selected-test execution; invalid, timed-out, or clean probes escalate to the full suite. |
| `guided-hybrid` | The same execution-guided policy after hybrid analysis. |
| `differential-static` | Clean-revision tracing through changed functions plus patched-outcome comparison. |
| `testmon` | Clean-suite dependency learning followed by pytest-testmon selection. |
| `testmon-static` | Testmon dependencies merged with static candidates and direct-module fallbacks. |

In benchmark mode the full suite is an evaluation oracle used to calculate recall. It is excluded from selected-policy cost unless the policy itself escalates.

## Runtime accounting

Analysis time includes graph construction, model prediction, differential clean tracing, or testmon dependency learning, depending on the policy. End-to-end policy time adds selected-suite execution or the full-suite execution after escalation. Repository copying, setup commands, collection, and benchmark preparation are excluded.

Runtime reduction is `1 - policy time / full-suite time`; speedup is `full-suite time / policy time`. Runtime reduction can be negative when analysis overhead exceeds the saved test time.

Interactive runs use one in-place progress display. Redirected output and CI fall back to plain text without terminal control sequences.

## Trust boundary

Benchmark manifests authorize repository code and setup commands. Commands are launched without a shell, but repository copies do not isolate processes, networks, credentials, or the host operating system. Run only trusted manifests and repositories.
