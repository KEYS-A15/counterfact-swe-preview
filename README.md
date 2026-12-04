# COUNTERFACT-SWE

**See what a Python patch could affect before you merge it.** Give COUNTERFACT-SWE a repository and a diff. It maps changed lines to Python symbols, follows their dependencies, and recommends which pytest tests to run first. The report explains why each test made the list.

![CI](https://github.com/KEYS-A15/counterfact-swe-preview/actions/workflows/ci.yml/badge.svg)

## Try it on a patch

The sample changes how a discount is calculated. The edit is in one function, but checkout totals and receipts both depend on it. In the demo, COUNTERFACT-SWE selects **three of the four tests**. They cover pricing, checkout, and receipt formatting. Inventory stays out of the recommendation.

You’ll need [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer.

```sh
git clone https://github.com/KEYS-A15/counterfact-swe-preview.git
cd counterfact-swe-preview
uv sync --frozen
uv run counterfact analyze --repo examples/sample_repo --diff examples/discount-regression.patch
```

The demo needs no model, API key, or model download. Add `--json` if you want to use the report in another tool.

## How the report is built

COUNTERFACT-SWE uses Python's AST to find the functions, classes, and modules touched by a diff. It walks back through imports and calls to find code that depends on them, then gives each candidate test a reason. The `validate` command can apply the patch and run selected tests in a temporary copy.

There is also an experimental model-backed agent. It records a prediction before reading detailed source, proposes a patch, and uses the same impact analysis to decide what to verify. If a selected test fails, the agent can make one repair attempt and save the original patch, failure, and retry in a trace.

## What the experiments found

On **100 historical regressions**, the static baseline selected an average of **9.4%** of each suite. It found every observed failing test in **56 cases**, with mean recall of **60.5%** across the cohort. That tradeoff is why the report is a starting point for verification. Static analysis can miss behavior that depends on runtime calls and configuration. [History-100 protocol and results](benchmarks/history-100/README.md)

In a separate **GPT-OSS repair pilot**, both arms started from the model's own failed patch. The arm that saw the test failure fixed **3 of 4** eligible attempts. The basic retry fixed **0 of 4**. Those wins cover two distinct bugs. An earlier run with authored partial patches found no evidence-only wins, and the two-model replication is pending. [Held-out repair benchmark](benchmarks/repair-heldout/README.md) · [Replication protocol](benchmarks/repair-heldout/REPLICATION.md)

## Explore the code

- [Architecture](ARCHITECTURE.md) explains the graph, diff mapping, test selection, and model boundaries.
- [Runbook](docs/RUNBOOK.md) covers the CLI, model providers, and benchmark commands.
- [Experiment protocol](docs/EXPERIMENT_PROTOCOL.md) explains how test selection and runtime are scored.

The CLI is packaged under `src/counterfact/`. CI builds the wheel, installs it in a clean environment, and runs the demo from outside the checkout. Repository copies protect the original files during validation. Run tests only from repositories you trust, since the copy runs with your local permissions.

[Apache 2.0](LICENSE) · Public preview of source commit `fdfc4f2f8b7c490e9aaf6c5a8c6e36d8aeeb4bfd`
