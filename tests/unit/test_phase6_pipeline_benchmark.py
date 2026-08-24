from __future__ import annotations

from dataclasses import replace

import pytest

from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.evaluation.phase6_pipeline import (
    Phase6BenchmarkSample,
    nearest_rank_percentile,
    sample_from_default_region_result,
    summarize_phase6_benchmark,
)

_HASH = "a" * 64


def _sample(
    index: int,
    *,
    total_ms: float,
    valid_commit: bool = True,
    status: str = "SUCCEEDED",
) -> Phase6BenchmarkSample:
    return Phase6BenchmarkSample(
        case_id=f"sample-{index:03d}",
        status=status,
        finish_outcome=(
            "VALIDATED_BENCHMARK_COMMIT"
            if valid_commit
            else f"OCR_UNAVAILABLE_NO_COMMIT_{status}"
        ),
        source_sha256=_HASH,
        capture_ms=4.0,
        crop_ms=1.0,
        preprocess_ms=2.0 if valid_commit else None,
        ocr_ms=300.0 if valid_commit else None,
        model_load_ms=0.0 if valid_commit else None,
        glossary_ms=0.1 if valid_commit else None,
        stage1_first_token_ms=100.0 if valid_commit else None,
        stage1_first_preview_ms=101.0 if valid_commit else None,
        stage1_ai_ms=250.0 if valid_commit else None,
        validation_ms=0.2 if valid_commit else None,
        benchmark_commit_ms=0.1 if valid_commit else None,
        total_stage1_ms=total_ms,
        output_sha256=_HASH if valid_commit else None,
    )


def test_summary_uses_nearest_rank_and_keeps_failed_attempts_in_total_latency() -> None:
    samples = (
        *tuple(_sample(index, total_ms=float(index + 1)) for index in range(99)),
        _sample(99, total_ms=900.0, valid_commit=False, status="AI_TIMEOUT"),
    )

    summary = summarize_phase6_benchmark(samples, warm_up_count=3)

    assert summary.sample_count == 100
    assert summary.valid_commit_count == 99
    assert summary.valid_commit_rate == 0.99
    assert summary.status_counts == {"AI_TIMEOUT": 1, "SUCCEEDED": 99}
    assert summary.latency["total_stage1"].count == 100
    assert summary.latency["total_stage1"].missing_count == 0
    assert summary.latency["total_stage1"].nearest_rank_p50_ms == 50.0
    assert summary.latency["total_stage1"].nearest_rank_p95_ms == 95.0
    assert summary.latency["stage1_ai"].count == 99
    assert summary.latency["stage1_ai"].missing_count == 1
    assert summary.exploratory_700ms_latency_met is True
    assert summary.phase_6_gate == "NOT_EVALUATED"
    assert summary.phase_9_overlay_gate == "NOT_EVALUATED"
    assert summary.evidence_class == "SYNTHETIC_NON_GATE"


def test_short_or_unwarmed_run_never_reports_exploratory_target_observation() -> None:
    samples = tuple(_sample(index, total_ms=500.0) for index in range(99))

    short = summarize_phase6_benchmark(samples, warm_up_count=3)
    cold = summarize_phase6_benchmark(
        (*samples, _sample(99, total_ms=500.0)),
        warm_up_count=2,
    )

    assert short.exploratory_700ms_latency_met is None
    assert cold.exploratory_700ms_latency_met is None


def test_raw_record_uses_the_strict_privacy_allowlist() -> None:
    record = _sample(1, total_ms=600.0).to_raw_record()

    assert record["source_sha256"] == _HASH
    assert record["output_sha256"] == _HASH
    assert set(record) == {
        "case_id",
        "source_sha256",
        "output_sha256",
        "status",
        "timings_ms",
        "finish_outcome",
    }


def test_sample_rejects_output_hash_on_failure_and_incomplete_valid_commits() -> None:
    sample = _sample(1, total_ms=600.0)

    with pytest.raises(ValueError, match="must be null"):
        replace(sample, finish_outcome="OCR_EXACT_NO_COMMIT_PROVIDER_ERROR")
    with pytest.raises(ValueError, match="complete stage evidence"):
        replace(sample, output_sha256=None)


def test_percentile_and_summary_validate_inputs() -> None:
    assert nearest_rank_percentile(tuple(float(value) for value in range(1, 101)), 0.95) == 95
    with pytest.raises(ValueError):
        nearest_rank_percentile((), 0.95)
    with pytest.raises(ValueError):
        nearest_rank_percentile((1.0,), 0.0)
    duplicate = (_sample(1, total_ms=1.0), _sample(1, total_ms=2.0))
    with pytest.raises(ValueError, match="unique"):
        summarize_phase6_benchmark(duplicate, warm_up_count=3)
    with pytest.raises(TypeError):
        summarize_phase6_benchmark(list(duplicate), warm_up_count=3)  # type: ignore[arg-type]


def _correlation() -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id="request-1",
        capture_group_id="capture-1",
        session_id="session-1",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("region-1", "sentence-1"),),
    )


def test_production_result_adapter_hashes_text_and_marks_ocr_mismatch_failed() -> None:
    result = DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=_correlation(),
        source_text="The lantern flicker5.",
        translation="등불이 깜빡인다.",
        mean_confidence=0.9,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            capture_ms=4,
            crop_ms=1,
            preprocess_ms=2,
            ocr_ms=300,
            model_load_ms=0,
            glossary_ms=0,
            stage1_first_token_ms=100,
            stage1_first_preview_ms=101,
            stage1_ai_ms=250,
            validation_ms=0.2,
            total_stage1_ms=560,
        ),
    )

    sample = sample_from_default_region_result(
        case_id="case-1",
        expected_source_text="The lantern flickers.",
        result=result,
        observed_ocr_text="The lantern flicker5.",
        benchmark_commit_ms=None,
        observed_total_stage1_ms=561,
    )

    assert sample.status == "OCR_MISMATCH"
    assert sample.ocr_exact_match is False
    assert sample.valid_commit is False
    assert sample.output_sha256 is None
    assert sample.finish_outcome == "OCR_MISMATCH_NO_COMMIT_SUCCEEDED"
    assert "lantern" not in str(sample.to_raw_record()).casefold()


def test_adapter_preserves_transient_ocr_exact_result_after_provider_failure() -> None:
    result = DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.PROVIDER_ERROR,
        correlation=_correlation(),
        source_text=None,
        translation=None,
        mean_confidence=0.9,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            capture_ms=4,
            crop_ms=1,
            preprocess_ms=2,
            ocr_ms=300,
            model_load_ms=0,
            glossary_ms=0,
            stage1_ai_ms=250,
            validation_ms=0,
            total_stage1_ms=557,
        ),
        error_type="StreamingChatTransportError",
    )

    sample = sample_from_default_region_result(
        case_id="case-2",
        expected_source_text="The lantern flickers.",
        result=result,
        observed_ocr_text="The lantern flickers.",
        benchmark_commit_ms=None,
        observed_total_stage1_ms=558,
    )

    assert sample.status == "PROVIDER_ERROR"
    assert sample.ocr_exact_match is True
    assert sample.valid_commit is False
    assert sample.output_sha256 is None
    assert sample.finish_outcome == "OCR_EXACT_NO_COMMIT_PROVIDER_ERROR"
