# COUNTERFACT-SWE — research preview architecture

COUNTERFACT-SWE estimates the impact of a proposed Python patch before applying it. The experimental agent core now produces and evaluates one model-proposed patch while retaining the deterministic static-analysis baseline.

The installable package lives in `src/counterfact/` and is imported as `counterfact`. The module paths below are relative to that package. Research runners, corpora, tests, and examples live at the repository root and run from a checkout.

## Data flow

1. `graph/` discovers Python files and parses ASTs into module, class, function, and method symbols. It records resolvable import and call dependencies as directed edges from dependent to dependency. Test functions are marked in the same graph.
2. `diff/` parses a unified diff, applies each hunk **in memory**, and maps changed old and new lines to the narrowest enclosing symbol. It never writes to the source repository.
3. `model.py` normalizes structured model requests, responses, usage, and errors across supported providers. It has no knowledge of impact analysis or test-selection policy.
4. `impact/` owns the domain prompts and policy. It either traverses reverse dependency edges directly or asks a model client to rank tests, then emits the same typed impact report. Static risk and uncertainty are transparent heuristics; they are not probabilities or calibrated estimates.
5. `validation/` can copy the repository to a temporary directory, apply the parsed patch there, run only recommended pytest nodes, and record observed failures. The source tree remains untouched.
6. `agent.py` first obtains a plan and contradiction forecast from one user obligation plus a file inventory. It then gives the frozen forecast and a bounded Python-source snapshot to the same `ModelClient` for a unified diff before reusing impact prediction and disposable validation. Every attempt can be appended as one JSONL trace row.
7. `benchmark/` loads versioned experiment manifests and creates separate patched copies for test collection, selected tests, and the full suite. It writes one self-contained JSON object per case so experiments can be resumed and aggregated.
8. `planner/` contains the deterministic action-policy helper used by later iterative control work.

## Scope and boundaries

The graph resolves local module imports, `from ... import ...`, direct calls, module-qualified calls, and common `self.method` calls. It cannot reliably resolve dynamic dispatch, runtime imports, monkey-patching, arbitrary aliases, or behavior changes. A changed line outside a definition maps to its module. Test recommendations include direct graph reachability and a clearly marked module-import fallback.

`analyze` is read-only. `validate --run-tests` executes untrusted repository tests in an isolated *filesystem copy*, not a security sandbox. It reports results for selected tests only; measuring recall requires a separate full-suite evaluation in Phase 2.

`agent` is also read-only against the source checkout. It reads Python files only after recording the forecast, caps source context at 24,000 characters, and runs only statically selected pytest nodes when explicitly requested. It is not an iterative agent, OS sandbox, or task-completion oracle. Malformed or truncated replies are retained as error traces.

`benchmark` executes trusted manifest commands without a shell. Filesystem copies prevent the three measured runs from sharing test artifacts, but they do not isolate processes, networks, credentials, or the host operating system. Real-repository experiments therefore require trusted inputs or a future container executor.

## Research seam

`agent --max-attempts 2 --run-tests` enables one repair. The host freezes the forecast and source context, supplies bounded failure evidence to a replacement-patch request, and retains the original failing nodes in the second selection. `AgentLoopTrace` stores both candidates and sums usage. Only pytest return code 1 with observed failures permits repair. Each patch is applied to a fresh copy of the original repository.

The graph, patch mapping, model client, predictor, validation runner, benchmark runner, and policy consume separate typed objects. Provider I/O can change independently from domain prompts, while later predictors can share the same report schema and evaluation harness.
