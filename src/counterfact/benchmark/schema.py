"""Serializable benchmark results and metrics."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass(slots=True)
class CommandResult:
    command: list[str]
    return_code: int | None
    duration_seconds: float
    timed_out: bool
    failures: list[str] = field(default_factory=list)
    collected_tests: list[str] = field(default_factory=list)
    output_tail: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class BenchmarkMetrics:
    total_tests: int
    selected_tests: int
    selected_fraction: float | None
    test_reduction: float | None
    full_suite_failures: int
    selected_failures: int
    confirmed_failures: list[str]
    missed_failures: list[str]
    failure_recall: float | None
    failure_precision: float | None
    safe_failure_selection: bool | None
    unknown_selected_tests: list[str]
    analysis_seconds: float
    collection_seconds: float
    selected_suite_seconds: float
    full_suite_seconds: float
    selected_to_full_time_ratio: float | None
    policy_selected_tests: int | None
    policy_test_reduction: float | None
    policy_failure_recall: float | None
    policy_safe_failure_selection: bool | None
    policy_to_full_time_ratio: float | None
    policy_seconds: float | None
    policy_runtime_reduction: float | None
    policy_speedup: float | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class BenchmarkResult:
    schema_version: int
    case_id: str
    repository: str
    revision: str | None
    diff: str
    status: str
    impact_report: dict[str, object]
    selected_run: CommandResult
    full_run: CommandResult
    collection_run: CommandResult
    metrics: BenchmarkMetrics
    baselines: dict[str, dict[str, object]]
    probe_run: CommandResult | None = None
    diagnostics: list[str] = field(default_factory=list)
    trial: int = 1
    execution_seed: int = 0

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        return data
