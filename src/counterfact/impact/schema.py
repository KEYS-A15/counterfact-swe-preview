"""Serializable Phase 1 report schema."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass(slots=True)
class ImpactReport:
    changed_symbols: list[dict[str, object]]
    affected_symbols: list[dict[str, object]]
    candidate_tests: list[dict[str, object]]
    risk_score: float
    uncertainty: float
    explanations: list[str]
    changed_files: list[str] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    recommended_action: str = "inspect_more_code"
    predictor: str = "static"
    provider: str | None = None
    model: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: int | None = None
    inference: dict[str, int | float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)
