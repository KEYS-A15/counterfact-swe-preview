# Repair development cohort

These three authored tasks check whether an optional repair helps on a small Python repository. Every task starts from the same unchanged [sample shop](../../examples/sample_repo). The agent receives only the corresponding issue text and the sample checkout. The evaluator uses the matching standalone pytest file in `oracles/`, outside that checkout.

| Task | Expected change | Behavior to preserve |
| --- | --- | --- |
| `discount-floor` | Over-discounted totals stop at zero across pricing, checkout, and receipts | Ordinary discounts |
| `requested-stock` | Availability checks a positive requested quantity against stock | Existing one-argument calls |
| `receipt-currency` | A keyword-only currency prefix appears before the amount | Default output and decimal formatting |

Run the deterministic cohort check from the repository root:

```shell
uv run --extra dev pytest tests/test_repair_development.py -q
```

Each test replays an unchanged candidate and a scripted first-to-repair pair. The unchanged candidate and incomplete first patch must fail the oracle. The corrected patch must pass. These are checks of the evaluation setup using authored patches.

## Run a model pilot

From the repository root in PowerShell, set `$model` to a model already installed in Ollama. Record the Git commit, provider, model version, and sampling settings with the results. Pick a new output directory for each pilot so traces from separate runs stay distinct.

```powershell
$model = 'YOUR_INSTALLED_MODEL'
$batch = 'results/repair-development-run-01'
New-Item -ItemType Directory -Path $batch -ErrorAction Stop | Out-Null

foreach ($task in 'discount-floor', 'requested-stock', 'receipt-currency') {
    $issue = (Get-Content -Raw "benchmarks/repair-development/issues/$task.txt").Trim()
    $trace = "$batch/$task.jsonl"
    uv run counterfact agent --repo examples/sample_repo --issue $issue --provider ollama --model $model --trace $trace --max-attempts 2 --run-tests
    if (Test-Path -LiteralPath $trace) {
        uv run counterfact evaluate-repair $trace --repo examples/sample_repo --tests "benchmarks/repair-development/oracles/$task.py" |
            Set-Content -Encoding utf8 "$batch/$task-report.json"
        if ($LASTEXITCODE -ne 0) { Write-Warning "Evaluation failed for $task" }
    } else {
        Write-Warning "No trace for $task. Record the failed invocation in the pilot denominator."
    }
}
```

A complete pilot allows up to six initial model calls and three repair calls. Replay makes zero model calls. Report gains, regressions, missing traces, evaluator errors, and incremental repair tokens and seconds across all three planned tasks. Keep evaluator time separate. The pilot uses authored tasks for development. Publication claims require an independent cohort.

## First local pilot

On November 21, 2026, Ollama ran `qwen2.5:7b-instruct-q5_K_M` (local model ID `a1040ddd2b49`) on checkout `24a352a` with the CLI defaults of seed 0 and temperature 0. All three first candidates were invalid unified diffs. The parser stopped on an unexpected, unprefixed function definition in each hunk before any candidate reached selected-test execution. No repair triggered.

The six initial calls consumed 3,529 reported tokens and 38.85 seconds of summed attempt wall time. Repair cost was zero. This run measures an obstacle to reaching the repair stage. Repair effectiveness remains unmeasured.

## Patch-format prompt follow-up

On November 21, 2026, we reran the same three tasks with the same local model ID and CLI sampling settings on base commit `46261c6`. The treatment appended the following text to `PATCH_INSTRUCTIONS` after one separating space and with a trailing newline:

```text
Use --- a/path and +++ b/path file headers and an @@ hunk header with exact old and new line counts. Every hunk body line starts with one space for unchanged context (including blank context lines), - for removed text, or + for added text. Preserve the original source indentation after that prefix. Use repository-relative paths and omit Markdown fences. Follow this format using the actual source:
--- a/example.py
+++ b/example.py
@@ -1,2 +1,2 @@
 def label():
-    return 'old'
+    return 'new'
```

| Task | First pilot | Format prompt |
| --- | --- | --- |
| Discount floor | Unprefixed hunk line | Unprefixed hunk line |
| Requested stock | Unprefixed hunk line | Unprefixed hunk line |
| Receipt currency | Unprefixed hunk line | Incorrect hunk line count |

Both runs produced zero valid patches. The format prompt used 3,735 reported tokens across six calls, 206 more than the first pilot. Summed attempt wall time was 36.36 seconds. Neither run reached selected-test execution. We retained the original prompt because the example increased token use and yielded no additional valid patch on this cohort. Both runs used one model and one attempt per task, so the result is specific to this pilot.

## Structured edits follow-up

On November 21, 2026, the same Ollama model and sampling settings ran the same three issues on base commit `b4591d8` with `--structured-edits`. This option requests exact source replacements and builds the unified diff locally.

| Task | Selected tests | Independent checks | First-attempt tokens |
| --- | --- | --- | ---: |
| Discount floor | Pass | Pass | 1,167 |
| Requested stock | Pass | Pass | 1,209 |
| Receipt currency | Pass | Fail | 1,204 |

All three candidates reached selected-test execution, compared with zero in each previous run. The six calls used 3,580 reported tokens and 27.99 seconds of summed attempt wall time. Repair never triggered because all selected tests passed.

The receipt candidate used `currency_prefix` for a keyword that the independent checks call `currency`. The issue did not specify the keyword's exact name. The patch also put the prefix before `Total:`, independently contradicting the requested placement before the amount. The recorded scores use the original checks for comparability. Repair efficacy remains unmeasured.

## Pilot with visible regression tests

The next pilot adds one visible regression test per task and explicitly names the `currency` keyword in the receipt issue. The independent pytest files stay outside the checkout and retain broader coverage. This changes the information available to the agent, so the earlier pilot is context for the change. Use the first and final candidates from each invocation as the paired comparison.

Use the same PowerShell pilot loop above with `--structured-edits`. Before running the agent for each task, prepare a fresh checkout copy in the new batch directory:

```powershell
$repo = "$batch/$task"
Copy-Item -LiteralPath examples/sample_repo -Destination $repo -Recurse -ErrorAction Stop
Copy-Item -LiteralPath "benchmarks/repair-development/visible/$task.py" -Destination "$repo/tests/test_visible_requirement.py" -ErrorAction Stop
$issueFile = if ($task -eq 'receipt-currency') { 'receipt-currency-visible' } else { $task }
$issue = (Get-Content -Raw "benchmarks/repair-development/issues/$issueFile.txt").Trim()
```

Pass `--repo $repo` to both `agent` and `evaluate-repair`. Keep each original oracle path. Report eligible failures, actual repairs, oracle gains and regressions, and incremental repair tokens and wall time. The deterministic cohort check also feeds scripted incomplete and corrected candidates through the real agent loop. Each visible test must trigger a repair, and the independent scorer must record a gain.

### Local Qwen result

On November 21, 2026, the same Qwen checkpoint (`a1040ddd2b49`) ran the three tasks with structured edits, seed 0, temperature 0, and a two-attempt cap on base commit `8fedc51` plus these fixtures.

| Task | First independent score | Final independent score | Extra repair tokens |
| --- | --- | --- | ---: |
| Discount floor | Pass | Pass | 0 |
| Requested stock | Pass | Pass | 0 |
| Receipt currency | Fail | Fail | 1,282 |

The visible receipt test showed that the patch produced `$Total: 8.00` instead of `Total: $8.00`. This triggered the only repair. The model returned an identical diff, the test failed again, and the agent stopped at the attempt limit. Repair added 4.44 seconds of attempt wall time and produced zero gains and zero regressions. Across the cohort, the initial attempts used 3,723 reported tokens and 29.28 seconds. This pilot establishes that visible test evidence can trigger the loop. One live repair is too little to estimate its effectiveness.

### Duplicate repair guard

A receipt-only rerun on base commit `a885145` with the guard enabled reproduced the duplicate. The initial candidate ran its selected tests and failed. The repair consumed 1,280 reported tokens, stopped as `duplicate_candidate`, and skipped the second selected-test run. The CLI returned exit code 1 and the trace kept both candidate patches. The guard saves the redundant verification run. The model call is still part of the recorded repair cost.

## Repeat the pilot across models

Run the same visible-test cohort once per model from a clean checkout at the same Git revision. Choose models already installed locally. COUNTERFACT-SWE starts Ollama automatically when the local connection is refused. In PowerShell:

```powershell
$batch = Join-Path $env:TEMP ("counterfact-repair-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
uv run --extra dev python scripts/run_repair_pilot.py --model qwen2.5:7b-instruct-q5_K_M --trials 1 --output "$batch/qwen"
uv run --extra dev python scripts/run_repair_pilot.py --model gpt-oss:20b --trials 1 --output "$batch/gpt-oss"
Get-Content "$batch/qwen/summary.json", "$batch/gpt-oss/summary.json"
```

One trial runs three tasks and allows up to nine model calls per model. Each trial index is used as the requested seed for all three tasks, with temperature zero. Provider support for sampling settings varies. Record the local checkpoint IDs from `ollama list` with the comparison.

The runner preserves each trace and writes each completed score to `scores.jsonl` as it goes. `summary.json` reports first and final passes, gains, regressions, agent errors, evaluator errors, duplicate repairs, and extra repair time and tokens. The token total includes reported usage, and `unknown_repair_tokens` counts repairs that supplied no token total. Keep agent errors in the planned denominator. The output directory must be new. An interrupted run retains completed scores and any saved trace for the task in progress.

### Focused repair feedback comparison

Run one Qwen trial with the same checkpoint and seed as the paired pilot to compare the focused repair prompt against the run at `187b755`. Use the original Qwen summary as the baseline. It scored 2/3 on both first and final candidates and spent 1,282 tokens on one duplicate repair. Compare gains, regressions, duplicate repairs, and repair tokens. The first-candidate prompt and attempt budget are the same in both runs. The new prompt prioritizes the expected and actual assertion results, and the trace identifies it as `counterfact-repair-v0.2`. A single triggered repair is a development result.

## Compare basic retries with test evidence

Both arms start from the same authored incomplete edit, frozen forecast, and clean source. Both see the issue, visible test source, and previous diff. The evidence arm also receives the failing test IDs and bounded pytest output. Each arm uses one model call per task and requests the same output cap of 2,048 tokens. The existing independent tests score the repairs.

```powershell
$batch = Join-Path $env:TEMP ("counterfact-repair-ablation-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
uv run --extra dev python scripts/run_repair_ablation.py --model qwen2.5:7b-instruct-q5_K_M --trials 2 --output "$batch"
Get-Content "$batch/summary.json"
```

One trial uses six calls per model. The summary counts matched outcomes by task and seed. Malformed or truncated repair replies count as failed repairs and appear in the arm's `invalid_model_outputs` count, which is a subset of `agent_errors`. Provider, execution, or evaluator errors leave the pair unscored. Each arm has its own scores, traces, and hashes of the prompts actually sent to the provider in `requests.jsonl`. Compare fixes, duplicate attempts, and reported repair tokens and attempt wall time. Each fixture starts with a failing oracle, so regressions from an initially passing candidate are measured in the end-to-end pilot.

The arms run consecutively for each task and seed, alternating which arm goes first. Two trials use seeds 0 and 1 and make 12 calls per model. Each task gets both orders across those trials. The summary gives the counts by first arm, and `pairs.jsonl` records the order and outcome for each completed pair. Use the three authored cases to verify the experiment. Publication comparisons need a larger independent cohort.

To test whether the repair format is blocking valid edits, repeat the command with `--block-edits` and a fresh output directory. Both arms receive the same IDs for top-level functions in the original sample shop. The model returns an ID and replacement function, and the runner resolves the original text locally. Unknown IDs count as invalid model output. The summary records the format under `repair_edit_format`. Compare invalid outputs and independent passes against the exact-text run at the same seeds and model settings.

Use `--task requested-stock --trials 2` for a four-call diagnostic rerun. This keeps the task's original order for seeds 0 and 1. An empty Ollama reply with `done_reason: stop` counts as a failed repair. Empty replies with other or missing stop reasons leave the pair unscored. The trace records the stop reason, any reported token counts, and whether thinking text was present. The thinking text itself is omitted. Check each arm's `scores.jsonl` for `model_error_details`.
