# Generated results

Benchmark JSONL files are generated here and ignored by default because they contain machine-specific paths and runtimes. Publish raw study artifacts in a versioned release or dedicated dataset once manifests, environments, and aggregation code are frozen.

To reproduce the harness pilot locally:

```shell
uv run counterfact benchmark --manifest benchmarks/pilot.toml --output results/pilot.jsonl
```
