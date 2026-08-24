from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256

from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
)

_VALIDATED_COMMIT = "VALIDATED_BENCHMARK_COMMIT"
_NO_COMMIT_PREFIXES = (
    "OCR_EXACT_NO_COMMIT_",
    "OCR_MISMATCH_NO_COMMIT_",
    "OCR_UNAVAILABLE_NO_COMMIT_",
)


def _non_empty_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be non-empty text.")
    return value


def _non_negative_ms(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be finite and non-negative.")
    return numeric


def _optional_ms(value: object, field_name: str) -> float | None:
    return None if value is None else _non_negative_ms(value, field_name)


def _optional_sha256(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string or None.")
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError(f"{field_name} must be a lowercase SHA-256 digest.")
    return value


@dataclass(frozen=True, slots=True)
class Phase6BenchmarkSample:
    """Sanitized request-level evidence for a synthetic Phase 6 run.

    Text is represented only by hashes so this type can be serialized without
    accidentally persisting OCR input or model output.
    """

    case_id: str
    status: str
    finish_outcome: str
    source_sha256: str
    capture_ms: float
    crop_ms: float
    preprocess_ms: float | None
    ocr_ms: float | None
    model_load_ms: float | None
    glossary_ms: float | None
    stage1_first_token_ms: float | None
    stage1_first_preview_ms: float | None
    stage1_ai_ms: float | None
    validation_ms: float | None
    benchmark_commit_ms: float | None
    total_stage1_ms: float
    output_sha256: str | None = None

    def __post_init__(self) -> None:
        _non_empty_text(self.case_id, "case_id")
        _non_empty_text(self.status, "status")
        _non_empty_text(self.finish_outcome, "finish_outcome")
        if self.finish_outcome != _VALIDATED_COMMIT and not self.finish_outcome.startswith(
            _NO_COMMIT_PREFIXES
        ):
            raise ValueError("finish_outcome is not a recognized benchmark outcome.")
        source_sha256 = _optional_sha256(self.source_sha256, "source_sha256")
        if source_sha256 is None:
            raise ValueError("source_sha256 is required.")
        object.__setattr__(self, "source_sha256", source_sha256)
        for field_name in ("capture_ms", "crop_ms", "total_stage1_ms"):
            object.__setattr__(
                self,
                field_name,
                _non_negative_ms(getattr(self, field_name), field_name),
            )
        for field_name in (
            "preprocess_ms",
            "ocr_ms",
            "model_load_ms",
            "glossary_ms",
            "stage1_first_token_ms",
            "stage1_first_preview_ms",
            "stage1_ai_ms",
            "validation_ms",
            "benchmark_commit_ms",
        ):
            object.__setattr__(
                self,
                field_name,
                _optional_ms(getattr(self, field_name), field_name),
            )
        object.__setattr__(
            self,
            "output_sha256",
            _optional_sha256(self.output_sha256, "output_sha256"),
        )
        if self.valid_commit:
            if self.status != DefaultRegionTranslationStatus.SUCCEEDED.value:
                raise ValueError("a valid commit requires SUCCEEDED status.")
            required = (
                "preprocess_ms",
                "ocr_ms",
                "model_load_ms",
                "glossary_ms",
                "stage1_first_token_ms",
                "stage1_first_preview_ms",
                "stage1_ai_ms",
                "validation_ms",
                "benchmark_commit_ms",
                "output_sha256",
            )
            missing = [field for field in required if getattr(self, field) is None]
            if missing:
                raise ValueError(
                    "valid commits require complete stage evidence: " + ", ".join(missing)
                )
        elif self.output_sha256 is not None:
            raise ValueError("output_sha256 must be null when there was no valid commit.")
        elif self.benchmark_commit_ms is not None:
            raise ValueError("benchmark_commit_ms must be null when there was no valid commit.")
        if (
            self.stage1_first_token_ms is not None
            and self.stage1_ai_ms is not None
            and self.stage1_first_token_ms > self.stage1_ai_ms
        ):
            raise ValueError("stage1_first_token_ms must not exceed stage1_ai_ms.")
        if (
            self.stage1_first_preview_ms is not None
            and self.stage1_ai_ms is not None
            and self.stage1_first_preview_ms > self.stage1_ai_ms
        ):
            raise ValueError("stage1_first_preview_ms must not exceed stage1_ai_ms.")

    @property
    def preprocess_ocr_ms(self) -> float | None:
        if self.preprocess_ms is None or self.ocr_ms is None:
            return None
        return self.preprocess_ms + self.ocr_ms

    @property
    def valid_commit(self) -> bool:
        return self.finish_outcome == _VALIDATED_COMMIT

    @property
    def ocr_exact_match(self) -> bool:
        return self.valid_commit or self.finish_outcome.startswith(
            "OCR_EXACT_NO_COMMIT_"
        )

    def to_raw_record(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "source_sha256": self.source_sha256,
            "output_sha256": self.output_sha256,
            "status": self.status,
            "timings_ms": {
                "capture": self.capture_ms,
                "crop": self.crop_ms,
                "preprocess": self.preprocess_ms,
                "ocr": self.ocr_ms,
                "model_load": self.model_load_ms,
                "glossary": self.glossary_ms,
                "stage1_first_token": self.stage1_first_token_ms,
                "stage1_first_preview": self.stage1_first_preview_ms,
                "stage1_ai": self.stage1_ai_ms,
                "validation": self.validation_ms,
                "benchmark_commit": self.benchmark_commit_ms,
                "total_stage1": self.total_stage1_ms,
            },
            "finish_outcome": self.finish_outcome,
        }


@dataclass(frozen=True, slots=True)
class LatencyAggregate:
    count: int
    missing_count: int
    nearest_rank_p50_ms: float | None
    nearest_rank_p95_ms: float | None
    maximum_ms: float | None

    def to_report(self) -> dict[str, object]:
        return {
            "count": self.count,
            "missing_count": self.missing_count,
            "nearest_rank_p50_ms": self.nearest_rank_p50_ms,
            "nearest_rank_p95_ms": self.nearest_rank_p95_ms,
            "maximum_ms": self.maximum_ms,
        }


@dataclass(frozen=True, slots=True)
class Phase6BenchmarkSummary:
    sample_count: int
    warm_up_count: int
    status_counts: dict[str, int]
    valid_commit_count: int
    valid_commit_rate: float
    ocr_exact_match_count: int
    ocr_exact_match_rate: float
    invalid_commit_count: int
    latency: dict[str, LatencyAggregate]
    exploratory_700ms_latency_met: bool | None
    phase_6_gate: str = "NOT_EVALUATED"
    phase_9_overlay_gate: str = "NOT_EVALUATED"
    evidence_class: str = "SYNTHETIC_NON_GATE"

    def to_report(self) -> dict[str, object]:
        return {
            "sample_count": self.sample_count,
            "warm_up_count": self.warm_up_count,
            "status_counts": dict(self.status_counts),
            "valid_commit_count": self.valid_commit_count,
            "valid_commit_rate": self.valid_commit_rate,
            "ocr_exact_match_count": self.ocr_exact_match_count,
            "ocr_exact_match_rate": self.ocr_exact_match_rate,
            "invalid_commit_count": self.invalid_commit_count,
            "latency": {
                name: aggregate.to_report()
                for name, aggregate in self.latency.items()
            },
            "exploratory_700ms_latency_met": self.exploratory_700ms_latency_met,
            "phase_6_gate": self.phase_6_gate,
            "phase_9_overlay_gate": self.phase_9_overlay_gate,
            "evidence_class": self.evidence_class,
        }


def nearest_rank_percentile(values: tuple[float, ...], percentile: float) -> float:
    if not values:
        raise ValueError("At least one latency value is required.")
    if isinstance(percentile, bool) or not isinstance(percentile, (int, float)):
        raise TypeError("percentile must be a number.")
    numeric_percentile = float(percentile)
    if not math.isfinite(numeric_percentile) or not 0 < numeric_percentile <= 1:
        raise ValueError("percentile must be in the interval (0, 1].")
    ordered = sorted(_non_negative_ms(value, "latency value") for value in values)
    rank = math.ceil(numeric_percentile * len(ordered))
    return ordered[rank - 1]


def _aggregate(values: tuple[float | None, ...]) -> LatencyAggregate:
    available = tuple(value for value in values if value is not None)
    missing_count = len(values) - len(available)
    if not available:
        return LatencyAggregate(0, missing_count, None, None, None)
    return LatencyAggregate(
        count=len(available),
        missing_count=missing_count,
        nearest_rank_p50_ms=nearest_rank_percentile(available, 0.50),
        nearest_rank_p95_ms=nearest_rank_percentile(available, 0.95),
        maximum_ms=max(available),
    )


def summarize_phase6_benchmark(
    samples: tuple[Phase6BenchmarkSample, ...],
    *,
    warm_up_count: int,
    invalid_commit_count: int = 0,
) -> Phase6BenchmarkSummary:
    if not isinstance(samples, tuple) or any(
        not isinstance(sample, Phase6BenchmarkSample) for sample in samples
    ):
        raise TypeError("samples must be a tuple of Phase6BenchmarkSample values.")
    if isinstance(warm_up_count, bool) or not isinstance(warm_up_count, int):
        raise TypeError("warm_up_count must be an integer.")
    if warm_up_count < 0:
        raise ValueError("warm_up_count must be non-negative.")
    if isinstance(invalid_commit_count, bool) or not isinstance(
        invalid_commit_count,
        int,
    ):
        raise TypeError("invalid_commit_count must be an integer.")
    if invalid_commit_count < 0:
        raise ValueError("invalid_commit_count must be non-negative.")
    case_ids = [sample.case_id for sample in samples]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("benchmark case_id values must be unique.")

    sample_count = len(samples)
    valid_commit_count = sum(sample.valid_commit for sample in samples)
    ocr_exact_match_count = sum(sample.ocr_exact_match for sample in samples)
    latency = {
        "capture": _aggregate(tuple(sample.capture_ms for sample in samples)),
        "crop": _aggregate(tuple(sample.crop_ms for sample in samples)),
        "preprocess": _aggregate(tuple(sample.preprocess_ms for sample in samples)),
        "ocr": _aggregate(tuple(sample.ocr_ms for sample in samples)),
        "preprocess_ocr": _aggregate(
            tuple(sample.preprocess_ocr_ms for sample in samples)
        ),
        "model_load": _aggregate(tuple(sample.model_load_ms for sample in samples)),
        "glossary": _aggregate(tuple(sample.glossary_ms for sample in samples)),
        "stage1_first_token": _aggregate(
            tuple(sample.stage1_first_token_ms for sample in samples)
        ),
        "stage1_first_preview": _aggregate(
            tuple(sample.stage1_first_preview_ms for sample in samples)
        ),
        "stage1_ai": _aggregate(tuple(sample.stage1_ai_ms for sample in samples)),
        "validation": _aggregate(tuple(sample.validation_ms for sample in samples)),
        "benchmark_commit": _aggregate(
            tuple(sample.benchmark_commit_ms for sample in samples)
        ),
        "total_stage1": _aggregate(
            tuple(sample.total_stage1_ms for sample in samples)
        ),
    }
    total_p95 = latency["total_stage1"].nearest_rank_p95_ms
    exploratory_target = None
    if sample_count >= 100 and warm_up_count >= 3 and total_p95 is not None:
        exploratory_target = total_p95 <= 700.0
    return Phase6BenchmarkSummary(
        sample_count=sample_count,
        warm_up_count=warm_up_count,
        status_counts=dict(sorted(Counter(sample.status for sample in samples).items())),
        valid_commit_count=valid_commit_count,
        valid_commit_rate=(valid_commit_count / sample_count if sample_count else 0.0),
        ocr_exact_match_count=ocr_exact_match_count,
        ocr_exact_match_rate=(
            ocr_exact_match_count / sample_count if sample_count else 0.0
        ),
        invalid_commit_count=invalid_commit_count,
        latency=latency,
        exploratory_700ms_latency_met=exploratory_target,
    )


def _text_sha256(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def sample_from_default_region_result(
    *,
    case_id: str,
    expected_source_text: str,
    result: DefaultRegionTranslationResult,
    observed_ocr_text: str | None,
    benchmark_commit_ms: float | None,
    observed_total_stage1_ms: float,
) -> Phase6BenchmarkSample:
    """Convert a production runner result without retaining model-visible text."""

    _non_empty_text(expected_source_text, "expected_source_text")
    if not isinstance(result, DefaultRegionTranslationResult):
        raise TypeError("result must be DefaultRegionTranslationResult.")
    succeeded = result.status is DefaultRegionTranslationStatus.SUCCEEDED
    if observed_ocr_text is not None and not isinstance(observed_ocr_text, str):
        raise TypeError("observed_ocr_text must be a string or None.")
    exact_match = observed_ocr_text == expected_source_text
    valid_commit = succeeded and exact_match and benchmark_commit_ms is not None
    result_status = result.status.value
    status = result_status
    if succeeded and not exact_match:
        status = "OCR_MISMATCH"
    if valid_commit:
        finish_outcome = _VALIDATED_COMMIT
    elif exact_match:
        finish_outcome = f"OCR_EXACT_NO_COMMIT_{result_status}"
    elif observed_ocr_text is None:
        finish_outcome = f"OCR_UNAVAILABLE_NO_COMMIT_{result_status}"
    else:
        finish_outcome = f"OCR_MISMATCH_NO_COMMIT_{result_status}"
    timings = result.timings
    return Phase6BenchmarkSample(
        case_id=case_id,
        status=status,
        finish_outcome=finish_outcome,
        source_sha256=_text_sha256(expected_source_text),
        capture_ms=timings.capture_ms,
        crop_ms=timings.crop_ms,
        preprocess_ms=timings.preprocess_ms,
        ocr_ms=timings.ocr_ms,
        model_load_ms=timings.model_load_ms,
        glossary_ms=timings.glossary_ms,
        stage1_first_token_ms=timings.stage1_first_token_ms,
        stage1_first_preview_ms=timings.stage1_first_preview_ms,
        stage1_ai_ms=timings.stage1_ai_ms,
        validation_ms=timings.validation_ms,
        benchmark_commit_ms=benchmark_commit_ms if valid_commit else None,
        total_stage1_ms=observed_total_stage1_ms,
        output_sha256=(
            _text_sha256(result.translation)
            if valid_commit and result.translation is not None
            else None
        ),
    )


__all__ = [
    "LatencyAggregate",
    "Phase6BenchmarkSample",
    "Phase6BenchmarkSummary",
    "nearest_rank_percentile",
    "sample_from_default_region_result",
    "summarize_phase6_benchmark",
]
