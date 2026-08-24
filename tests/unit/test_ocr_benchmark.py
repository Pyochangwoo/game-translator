from __future__ import annotations

import pytest

from game_translator.infrastructure.ocr.benchmark import (
    OcrBenchmarkSample,
    OcrBenchmarkScope,
    nearest_rank_percentile,
    summarize_ocr_benchmark,
)


def _sample(
    index: int,
    *,
    exact: bool = True,
    total_ms: float = 100,
    error_code: str | None = None,
) -> OcrBenchmarkSample:
    return OcrBenchmarkSample(
        sample_id=f"sample-{index:03d}",
        expected_text="expected",
        actual_text="expected" if exact and error_code is None else "different",
        preprocess_ms=total_ms * 0.25,
        ocr_ms=total_ms * 0.75,
        error_code=error_code,
    )


def test_nearest_rank_percentile_uses_ceiling_rank() -> None:
    values = tuple(float(value) for value in range(1, 101))

    assert nearest_rank_percentile(values, 0.95) == 95.0
    assert nearest_rank_percentile((1.0, 2.0), 0.95) == 2.0


def test_actual_frozen_complete_run_reports_metrics_but_not_a_gate_verdict() -> None:
    samples = tuple(
        _sample(index, exact=index < 95, total_ms=index + 1)
        for index in range(100)
    )

    result = summarize_ocr_benchmark(
        samples,
        scope=OcrBenchmarkScope.ACTUAL_GAME_FROZEN,
        warm_up_count=3,
    )

    assert result.sample_count == 100
    assert result.exact_match_count == 95
    assert result.exact_match_rate == 0.95
    assert result.nearest_rank_p95_ms == 95.0
    assert result.failure_count == 0
    assert result.quality_target_met is True
    assert result.latency_target_met is True
    assert result.gate_eligible is False
    assert any(
        "evidence was not verified" in reason
        for reason in result.gate_ineligibility_reasons
    )
    assert result.phase_gate_passed is None


def test_target_misses_are_reported_without_claiming_a_formal_gate_failure() -> None:
    low_quality = tuple(
        _sample(index, exact=index < 94, total_ms=100) for index in range(100)
    )
    slow = tuple(_sample(index, total_ms=400) for index in range(100))

    quality_result = summarize_ocr_benchmark(
        low_quality,
        scope=OcrBenchmarkScope.ACTUAL_GAME_FROZEN,
        warm_up_count=3,
    )
    latency_result = summarize_ocr_benchmark(
        slow,
        scope=OcrBenchmarkScope.ACTUAL_GAME_FROZEN,
        warm_up_count=3,
    )

    assert quality_result.quality_target_met is False
    assert quality_result.gate_eligible is False
    assert quality_result.phase_gate_passed is None
    assert latency_result.latency_target_met is False
    assert latency_result.gate_eligible is False
    assert latency_result.phase_gate_passed is None


@pytest.mark.parametrize(
    ("scope", "count", "warmups", "failed", "reason"),
    [
        (OcrBenchmarkScope.SYNTHETIC_NON_GATE, 100, 3, False, "not the frozen"),
        (OcrBenchmarkScope.ACTUAL_GAME_UNFROZEN, 100, 3, False, "not the frozen"),
        (OcrBenchmarkScope.ACTUAL_GAME_FROZEN, 99, 3, False, "below 100"),
        (OcrBenchmarkScope.ACTUAL_GAME_FROZEN, 100, 2, False, "fewer than 3"),
        (OcrBenchmarkScope.ACTUAL_GAME_FROZEN, 100, 3, True, "failed or timed-out"),
    ],
)
def test_incomplete_or_non_gate_run_can_never_report_phase_gate_pass(
    scope: OcrBenchmarkScope,
    count: int,
    warmups: int,
    failed: bool,
    reason: str,
) -> None:
    samples = tuple(
        _sample(index, error_code="TIMEOUT" if failed and index == 0 else None)
        for index in range(count)
    )

    result = summarize_ocr_benchmark(samples, scope=scope, warm_up_count=warmups)

    assert result.gate_eligible is False
    assert result.phase_gate_passed is None
    assert any(reason in blocker for blocker in result.gate_ineligibility_reasons)
    if failed:
        assert result.failure_count == 1
        assert result.exact_match_count == count - 1


def test_benchmark_models_and_summary_reject_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        OcrBenchmarkSample("", "", "", 0, 0)
    with pytest.raises(ValueError):
        OcrBenchmarkSample("id", "", None, 0, 0)
    with pytest.raises(ValueError):
        OcrBenchmarkSample("id", "", "", -1, 0)
    duplicate = (_sample(1), _sample(1))
    with pytest.raises(ValueError, match="unique"):
        summarize_ocr_benchmark(
            duplicate,
            scope=OcrBenchmarkScope.SYNTHETIC_NON_GATE,
            warm_up_count=0,
        )
    with pytest.raises(TypeError):
        summarize_ocr_benchmark(
            [_sample(1)],  # type: ignore[arg-type]
            scope=OcrBenchmarkScope.SYNTHETIC_NON_GATE,
            warm_up_count=0,
        )
