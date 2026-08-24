from __future__ import annotations

from dataclasses import replace

import pytest
from tools.benchmark_phase6_pipeline import (
    DEFAULT_FIXTURE,
    EXPERIMENT_ID,
    _Batch,
    _load_cases,
    _split_dialogue_lines,
    _validate_frozen_manifest,
    build_artifacts,
)

from game_translator.evaluation.phase6_pipeline import Phase6BenchmarkSample

_HASH = "a" * 64


def _sample(index: int) -> Phase6BenchmarkSample:
    return Phase6BenchmarkSample(
        case_id=f"case-{index:03d}",
        status="SUCCEEDED",
        finish_outcome="VALIDATED_BENCHMARK_COMMIT",
        source_sha256=_HASH,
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
        benchmark_commit_ms=0.1,
        total_stage1_ms=560,
        output_sha256=_HASH,
    )


def _frozen_manifest(implementation: dict[str, str]) -> dict[str, object]:
    return {
        "experiment_id": EXPERIMENT_ID,
        "status": "FROZEN",
        "evidence_scope": "SYNTHETIC",
        "evidence_class": "PREREGISTERED_EXPERIMENT",
        "registration": {
            "timing": "PROSPECTIVE",
            "registered_before_execution": True,
            "manifest_frozen": True,
        },
        "gate": {"eligibility": "NON_GATE", "outcome": "NOT_EVALUATED"},
        "reproducibility": {
            "fixture_sha256": _HASH,
            "model_sha256": _HASH,
            "executable_sha256": _HASH,
            "implementation_hashes": [
                {"path": path, "sha256": digest, "verification": "INDEPENDENTLY_VERIFIED"}
                for path, digest in implementation.items()
            ],
        },
        "raw_evidence": {
            "available": False,
            "seal_status": "NOT_AVAILABLE",
            "artifacts": [],
        },
    }


def test_frozen_manifest_must_match_all_execution_hashes() -> None:
    implementation = {"tool.py": _HASH}
    manifest = _frozen_manifest(implementation)

    _validate_frozen_manifest(
        manifest,
        fixture_sha256=_HASH,
        model_sha256=_HASH,
        server_sha256=_HASH,
        implementation_hashes=implementation,
    )

    with pytest.raises(ValueError, match="fixture SHA-256"):
        _validate_frozen_manifest(
            manifest,
            fixture_sha256="b" * 64,
            model_sha256=_HASH,
            server_sha256=_HASH,
            implementation_hashes=implementation,
        )
    with pytest.raises(ValueError, match="implementation hashes"):
        _validate_frozen_manifest(
            manifest,
            fixture_sha256=_HASH,
            model_sha256=_HASH,
            server_sha256=_HASH,
            implementation_hashes={"tool.py": "b" * 64},
        )


def test_artifacts_are_synthetic_non_gate_and_never_contain_raw_text() -> None:
    batch = _Batch(
        warmups=[_sample(index) for index in range(100, 103)],
        samples=[_sample(index) for index in range(100)],
    )

    artifacts = build_artifacts(
        run_id="run-test",
        manifest_sha256=_HASH,
        batch=batch,
        environment={"server": "sanitized"},
    )

    raw = artifacts["raw-samples.json"]
    summary = artifacts["summary.json"]
    serialized = str(raw).casefold()
    assert raw["classification"] == "SYNTHETIC_NON_GATE"
    assert summary["phase_6_actual_game_gate"] == "NOT_EVALUATED"
    assert summary["phase_9_overlay_gate"] == "NOT_EVALUATED"
    assert "source_text" not in serialized
    assert all("source_text" not in item for item in raw["samples"])
    assert all("ocr_text" not in item for item in raw["samples"])
    assert all("translation" not in item for item in raw["samples"])
    assert all(
        set(item)
        == {
            "case_id",
            "source_sha256",
            "output_sha256",
            "status",
            "timings_ms",
            "finish_outcome",
        }
        for item in raw["samples"]
    )
    assert summary["summary"]["sample_count"] == 100


def test_artifact_builder_rejects_duplicate_or_incomplete_measurement() -> None:
    complete = _Batch(
        warmups=[_sample(index) for index in range(100, 103)],
        samples=[_sample(index) for index in range(100)],
    )
    duplicate = replace(_sample(99), case_id="case-000")
    complete.samples[-1] = duplicate

    with pytest.raises(ValueError, match="distinct"):
        build_artifacts(
            run_id="run-test",
            manifest_sha256=_HASH,
            batch=complete,
            environment={},
        )


def test_synthetic_source_split_preserves_exact_sentence_and_balances_lines() -> None:
    source = "The archive contains records from a timeline we never visited."

    first, second = _split_dialogue_lines(source)

    assert f"{first} {second}" == source
    assert abs(len(first) - len(second)) <= 10


def test_repository_fixture_selects_103_distinct_cases() -> None:
    cases = _load_cases(DEFAULT_FIXTURE)

    assert len(cases) == 103
    assert len({case.case_id for case in cases}) == 103
    assert len({case.source_text for case in cases}) == 103
