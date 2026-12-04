# Phase 2 experiment protocol

This document fixes the evaluation rules before COUNTERFACT-SWE is tested on real repositories. Changes to the protocol must be versioned and reported with results.

## Research questions

- **RQ1 — failure recall:** What fraction of tests that fail under a candidate patch does the static predictor select?
- **RQ2 — reduction:** What fraction of the collected suite can be skipped while preserving observed failure recall?
- **RQ3 — cost:** Does analysis plus selected-test execution take less wall-clock time than the full suite?
- **RQ4 — structural impact:** How accurately does the predicted affected-symbol set recover symbols executed by tests whose behavior changes? This requires coverage-grounded labels and is not answered by the initial harness.
- **RQ5 — agent utility:** Does pre-execution prediction reduce environment interactions or improve task success? This belongs to Phase 5 and must not be inferred from Phase 2 test-selection results.
- **RQ6 — action policy:** Can a Python execution probe choose between static selections and the full suite while preserving observed failure recall, and does adding an LLM improve that tradeoff enough to justify its cost?
- **RQ7 — differential execution:** Can clean-revision function-entry traces remove static false positives while preserving observed failure recall on the patched revision?

## Experimental unit

One case contains an immutable base repository revision, one candidate unified diff, a pinned environment specification, and deterministic collection and test commands. COUNTERFACT-SWE analyzes the base tree and candidate diff before the patch is applied. The harness then creates independent patched copies for collection, selected tests, and the full suite.

The full patched suite supplies the initial observed-failure ground truth. This label is intentionally narrow: passing tests may still execute changed behavior, and a patch may be semantically risky without causing any existing test to fail.

## Initial metrics

- `failure_recall = full-suite failures also observed in the selected run / all full-suite failures`
- `failure_precision = failures in selected run / selected tests`
- `test_reduction = 1 - selected tests / collected tests`
- selected/full wall-clock ratio
- analyzer wall-clock time
- missed failure node IDs
- selected node IDs absent from collection
- policy failure recall and test reduction after applying the recommended action

The execution-guided policy runs the predicted candidate tests first. It keeps the reduced suite only when that probe completes normally and observes at least one failure; otherwise it escalates to the full suite. Recall is computed from failures actually observed by each run, including parameterized pytest node IDs.

The post-validation `differential-static` study runs static candidates on the clean revision with a Python function-entry tracer, then executes trace-positive tests on the patched revision. Missing trace evidence, module-only changes, failed clean tests, invalid traces, and timeouts escalate to the full suite. The probe command, output, timing, reached symbols, and clean-versus-patched failure counts are retained in schema-v2 results. Version one traces the pytest execution thread only; worker threads and child processes remain an explicit limitation.

Cases with collection errors, infrastructure errors, or timeouts are reported as errors and excluded from aggregate effectiveness metrics. Cases with no full-suite failures have undefined failure precision/recall for research aggregation; they remain useful for reduction and runtime measurements.

## Baselines

Every case records the full suite and tests located in changed test files. The real-repository study will add import-only selection and `pytest-testmon`. Baselines must use the same repository revision, patch, environment, timeout, and test collection.

## Pilot and main study

The checked-in synthetic case verifies the harness and expected metric calculations. Its results are not evidence of generalization.

The first real-repository pilot contains five validated behavior-changing commits from three Python projects. It was used to debug the protocol and freeze the result schema.

The main-study corpus contains 100 admitted non-merge bug-fix commits dated 2020 or later from four Python projects. They were selected round-robin from 189 candidates: 22 `boltons`, 28 `cachetools`, 23 `humanize`, and 27 `more-itertools` cases. Each commit changes at least one production Python file and one test Python file; reverse patches retain the fixed tests and alter at most four production files. Admission requires a reproducible environment, pytest node collection, a patch that applies cleanly, an observed patched-suite failure, and suite completion within the declared timeout. Exclusions and reasons must be published with raw JSONL results. Multiple commits from one repository must remain grouped during any learned-model train/test split to prevent repository leakage.

The held-out pilot freezes ten BugsInPy cases from FastAPI, Luigi, PySnooper, and Sanic before evaluation. These projects do not occur in the 100-case development corpus. Predictor policy and thresholds must remain unchanged while these cases are evaluated; environment failures are reported rather than replaced after results are observed.

The external-validation corpus preserves those ten cases and adds fifteen cases from seven previously unseen BugsInPy projects. Projects requiring an in-place native build or heavyweight machine-learning runtime are outside this phase; the remaining additions are selected in ascending bug-ID order, round-robin by project, before predictor execution. The resulting 25 cases span eleven projects absent from History-100. All cases use Python 3.8 because uv does not distribute the Python 3.6 and 3.7 runtimes declared by twelve additions; the override is recorded per case. Predictor policy and thresholds remain frozen, and environment failures are reported rather than replaced.

## Reproducibility and validity

Manifests pin revisions and commands. Dependency lock files or immutable container digests should pin environments. The harness retains command arguments, return codes, runtimes, output tails, predictions, failures, diagnostics, and execution seed for every case. It resets Python hashing and standard-library randomness before collection and before each pytest test so selected and full-suite outcomes use the same per-test random state.

LLM studies must record provider, model, temperature, seed when supported, and trial number. Repeated Ollama trials use sequential seeds from a declared starting seed and report raw rows plus per-case means and population standard deviations.

Known threats include nondeterministic tests, order dependence, platform differences, incomplete suites, dynamic Python behavior, static call-resolution misses, and historical dependencies that no longer install. Reruns should identify flaky cases; exclusions must be recorded rather than silently dropped.
