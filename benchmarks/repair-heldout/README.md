# Held-out historical repair benchmark

The development pilot tuned the repair workflow on three authored shop tasks. This separate cohort uses eight public bug fixes across boltons, humanize, and more-itertools. The manifest freezes each upstream fix and its first parent, the issue statement, an authored partial repair, and two test bodies. These public cases are held out from prompt tuning. They may have appeared in model training.

The runner extracts the affected top-level function from the buggy parent, drops its docstring, and copies only the support code listed in the manifest. The two humanize cases use a small standalone context, including a fixed English thousands separator in the rounding case. The unit of evaluation is a function slice.

Use the three ignored Git clones listed in the [history benchmark setup](../history-100/README.md). The runner reads pinned commits without switching their branches. Check all eight cases offline before starting the model runs.

```powershell
$batch = Join-Path $env:TEMP ("counterfact-heldout-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$manifest = 'benchmarks/repair-heldout/cases.toml'
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --validate-only --output "$batch/check"
```

The offline check runs through the same repair loop. Every partial candidate must trigger repair and fail the independent tests. The upstream replacement must then pass the visible and independent tests. The model sees only the buggy slice, the issue, the partial diff, and the visible test source. Only the evidence arm receives the observed failure. Independent tests never enter the agent checkout.

```powershell
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --model qwen2.5:7b-instruct-q5_K_M --output "$batch/qwen"
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --model gpt-oss:20b --output "$batch/oss"
```

Each model run makes 32 calls across two seeds. Both arms use block IDs, one repair call, and the same 2,048-token output cap. Each task gets both run orders. Keep `pairs.jsonl` and `summary.json` with the manifest hash and source pins. Report paired wins, empty replies, invalid outputs, and token totals, including unknown usage. Separate empty replies from other invalid outputs when describing failures, since a completed empty reply is included in both counts.

The initial run at `cc19d1a` misclassified some model-generated import and syntax failures as evaluator errors. Offline replay of those errors gave the corrected counts below. Other recorded outcomes were carried over from the original run.

| Model and scoring | Both passed | Basic only | Evidence only | Neither passed | Unscored |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen 2.5 7B, original | 0 | 0 | 0 | 13 | 3 |
| Qwen 2.5 7B, corrected | 0 | 0 | 0 | 16 | 0 |
| GPT-OSS 20B, original | 12 | 1 | 0 | 0 | 3 |
| GPT-OSS 20B, corrected | 12 | 1 | 0 | 1 | 2 |

Block replacements now have to contain one definition with the targeted function name. The evaluator compiles changed Python files before running the independent tests. The two remaining unscored pairs involved an Ollama output-cap hit and an HTTP 500.

To measure repair on failures the model produces itself, add `--model-first` and use a fresh output directory. A fixed planning prompt context keeps the cost to one first-patch call per task and seed. When a valid first patch produces an observed failure in the visible test, the runner gives that same first patch and frozen context to both repair arms. Only the evidence arm receives the observed failure output. Private tests score each patch independently of eligibility.

```powershell
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --model gpt-oss:20b --model-first --output "$batch/oss-model-first"
```

Two trials make 16 initial calls plus two calls per eligible pair, for at most 48 calls per model. The summary includes how often repair was eligible, how many visible passes still failed the independent tests, and the repair outcomes and cost for each arm. The scheduled order alternates by task and seed. Check `first_arm_counts` for the actual split among eligible pairs. A run can finish with zero eligible repairs.

Use `initial_invalid_reasons` and each arm's `invalid_reasons` to distinguish malformed replies, empty edit lists, unknown block IDs, repeated file edits, and invalid function replacements. When the block parser rejects a reply, its trace and score row record `invalid_output_reason` and the original token usage. The diagnostic contains only a reason code. Empty final answers from the provider have their own category.

The [replication protocol](./REPLICATION.md) freezes eight additional historical bugs and a two-model comparison before the live runs.
