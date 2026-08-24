from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum


class OcrBenchmarkScope(StrEnum):
    SYNTHETIC_NON_GATE = "SYNTHETIC_NON_GATE"
    ACTUAL_GAME_UNFROZEN = "ACTUAL_GAME_UNFROZEN"
    ACTUAL_GAME_FROZEN = "ACTUAL_GAME_FROZEN"


def _finite_non_negative(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be finite and non-negative.")
    return numeric


@dataclass(frozen=True, slots=True)
class OcrBenchmarkSample:
    sample_id: str
    expected_text: str
    actual_text: str | None
    preprocess_ms: float
    ocr_ms: float
    error_code: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.sample_id, str) or not self.sample_id.strip():
            raise ValueError("sample_id must be a non-empty string.")
        if not isinstance(self.expected_text, str):
            raise TypeError("expected_text must be a string.")
        if self.actual_text is not None and not isinstance(self.actual_text, str):
            raise TypeError("actual_text must be a string or None.")
        if self.error_code is not None and (
            not isinstance(self.error_code, str) or not self.error_code.strip()
        ):
            raise ValueError("error_code must be a non-empty string or None.")
        if self.error_code is None and self.actual_text is None:
            raise ValueError("A successful sample must provide actual_text.")
        object.__setattr__(
            self,
            "preprocess_ms",
            _finite_non_negative(self.preprocess_ms, "preprocess_ms"),
        )
        object.__setattr__(
            self,
            "ocr_ms",
            _finite_non_negative(self.ocr_ms, "ocr_ms"),
        )

    @property
    def failed(self) -> bool:
        return self.error_code is not None

    @property
    def exact_match(self) -> bool:
        return not self.failed and self.actual_text == self.expected_text

    @property
    def preprocess_ocr_ms(self) -> float:
        return self.preprocess_ms + self.ocr_ms


@dataclass(frozen=True, slots=True)
class OcrBenchmarkSummary:
    scope: OcrBenchmarkScope
    sample_count: int
    warm_up_count: int
    exact_match_count: int
    exact_match_rate: float
    failure_count: int
    nearest_rank_p95_ms: float | None
    exact_match_target: float
    p95_target_ms: float
    quality_target_met: bool
    latency_target_met: bool
    gate_eligible: bool
    gate_ineligibility_reasons: tuple[str, ...]
    phase_gate_passed: bool | None


def nearest_rank_percentile(values: tuple[float, ...], percentile: float) -> float:
    if not values:
        raise ValueError("At least one benchmark value is required.")
    if isinstance(percentile, bool) or not isinstance(percentile, (int, float)):
        raise TypeError("percentile must be a number.")
    percentile_value = float(percentile)
    if not math.isfinite(percentile_value) or not 0 < percentile_value <= 1:
        raise ValueError("percentile must be in the interval (0, 1].")
    ordered = sorted(_finite_non_negative(value, "benchmark value") for value in values)
    rank = math.ceil(percentile_value * len(ordered))
    return ordered[rank - 1]


def summarize_ocr_benchmark(
    samples: tuple[OcrBenchmarkSample, ...],
    *,
    scope: OcrBenchmarkScope,
    warm_up_count: int,
    exact_match_target: float = 0.95,
    p95_target_ms: float = 350.0,
    minimum_sample_count: int = 100,
) -> OcrBenchmarkSummary:
    if not isinstance(samples, tuple) or any(
        not isinstance(sample, OcrBenchmarkSample) for sample in samples
    ):
        raise TypeError("samples must be a tuple of OcrBenchmarkSample values.")
    if not isinstance(scope, OcrBenchmarkScope):
        raise TypeError("scope must be OcrBenchmarkScope.")
    if isinstance(warm_up_count, bool) or not isinstance(warm_up_count, int):
        raise TypeError("warm_up_count must be an integer.")
    if warm_up_count < 0:
        raise ValueError("warm_up_count must be non-negative.")
    if isinstance(minimum_sample_count, bool) or not isinstance(minimum_sample_count, int):
        raise TypeError("minimum_sample_count must be an integer.")
    if minimum_sample_count <= 0:
        raise ValueError("minimum_sample_count must be positive.")
    target = _finite_non_negative(exact_match_target, "exact_match_target")
    if target > 1:
        raise ValueError("exact_match_target must be between 0 and 1.")
    latency_target = _finite_non_negative(p95_target_ms, "p95_target_ms")
    if latency_target <= 0:
        raise ValueError("p95_target_ms must be positive.")
    sample_ids = [sample.sample_id for sample in samples]
    if len(sample_ids) != len(set(sample_ids)):
        raise ValueError("benchmark sample_id values must be unique.")

    sample_count = len(samples)
    exact_match_count = sum(sample.exact_match for sample in samples)
    failure_count = sum(sample.failed for sample in samples)
    exact_match_rate = exact_match_count / sample_count if sample_count else 0.0
    p95_ms = (
        nearest_rank_percentile(
            tuple(sample.preprocess_ocr_ms for sample in samples),
            0.95,
        )
        if samples
        else None
    )
    quality_target_met = exact_match_rate >= target
    latency_target_met = p95_ms is not None and p95_ms <= latency_target

    reasons: list[str] = []
    if scope is not OcrBenchmarkScope.ACTUAL_GAME_FROZEN:
        reasons.append("scope is not the frozen actual-game fixture set")
    if sample_count < minimum_sample_count:
        reasons.append(f"sample count is below {minimum_sample_count}")
    if warm_up_count < 3:
        reasons.append("fewer than 3 successful warm-up runs")
    if failure_count:
        reasons.append(f"{failure_count} failed or timed-out samples")
    # This low-level helper cannot prove that the caller loaded the canonical
    # frozen fixture set, preserved raw results, or used the approved model
    # artifact.  Keep the formal verdict fail-closed until a higher-level Gate
    # evaluator verifies those repository-bound evidence records.
    if not reasons:
        reasons.append("formal fixture, model, and raw-result evidence was not verified")
    gate_eligible = False
    phase_gate_passed = None
    return OcrBenchmarkSummary(
        scope=scope,
        sample_count=sample_count,
        warm_up_count=warm_up_count,
        exact_match_count=exact_match_count,
        exact_match_rate=exact_match_rate,
        failure_count=failure_count,
        nearest_rank_p95_ms=p95_ms,
        exact_match_target=target,
        p95_target_ms=latency_target,
        quality_target_met=quality_target_met,
        latency_target_met=latency_target_met,
        gate_eligible=gate_eligible,
        gate_ineligibility_reasons=tuple(reasons),
        phase_gate_passed=phase_gate_passed,
    )
