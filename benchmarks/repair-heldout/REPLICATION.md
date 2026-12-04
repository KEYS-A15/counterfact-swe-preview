# Replication protocol for model-generated repair

Does visible test-failure output help a model repair its own first patch? The original eight-case experiment produced three evidence-only wins across two bugs with GPT-OSS. This replication uses eight different upstream fixes from the same three projects. Run it separately from the original and report both cohorts. The two cohorts give 16 distinct bugs. Public source history may overlap model training.

`replication.toml` freezes the task order, commit IDs, function slices, issue wording, visible tests, and separate independent tests. Cases cover iterator behavior, numeric formatting, word inflection, and backoff edge conditions. Each uses a top-level Python function and a standalone context. The inflection slice uses a reduced irregular-word table. Tests exercise the historical bug and preserve neighboring behavior.

Run the offline check before either model. It uses authored partial patches and pinned upstream fixes to verify the test harness. Live eligibility comes from the model's own first patch failing the visible test. Both repair arms get the same patch, and only the evidence arm gets the failure output.

```powershell
$batch = Join-Path $env:TEMP ("counterfact-replication-" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
$manifest = 'benchmarks/repair-heldout/replication.toml'
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --validate-only --output "$batch/check"
```

Use one checkout for both runs. Record the local model IDs from `ollama list` along with the checkout revision and manifest hash in the outputs. Use seeds 0 and 1 with temperature zero and the existing 2,048-token cap. Finish both planned runs before changing prompts, scoring, or cases. Record any interruptions and keep partial artifacts.

```powershell
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --model gpt-oss:20b --model-first --trials 2 --output "$batch/oss"
uv run --frozen --extra dev python scripts/run_heldout_repair.py --manifest $manifest --model qwen2.5:7b-instruct-q5_K_M --model-first --trials 2 --output "$batch/qwen"
Get-Content "$batch/oss/summary.json", "$batch/qwen/summary.json"
```

For each model, report all 16 first attempts, the number eligible, and the five paired outcomes from `pairs.jsonl`. The primary comparison is evidence-only wins versus basic-only wins among eligible pairs with a score. List the distinct bugs behind those wins and how often results repeat across seeds. Seeds are repeated measurements of a bug. Also report independent passes before and after repair, invalid outputs by reason, unscored causes, actual first-arm counts, and reported tokens with missing usage counts. A model with no scored eligible pairs supplies first-patch results only.

Each model uses 16 initial requests plus two per eligible pair, up to 48 requests. The offline check makes no model requests.
