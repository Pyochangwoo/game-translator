from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tools.evaluate_phase5_actual_model import build_report

from game_translator.application.ports.translation import ChatCompletionRequest
from game_translator.domain.translation import TextDelta, TranslationStage
from game_translator.evaluation.phase5_actual import (
    CaseRunEvidence,
    Phase5ActualEvaluation,
    StageRunEvidence,
    evaluate_actual_model_cases,
    schema_without_max_length,
)
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)


class ManualClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class ScriptedActualProvider:
    def __init__(
        self,
        clock: ManualClock,
        output_for: Callable[[ChatCompletionRequest], str],
    ) -> None:
        self.clock = clock
        self.output_for = output_for
        self.requests: list[ChatCompletionRequest] = []

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        self.requests.append(request)
        output = self.output_for(request)
        split_at = max(1, len(output) // 2)
        for offset in range(0, len(output), split_at):
            assert not is_cancelled()
            self.clock.advance(0.05)
            yield TextDelta(request.correlation, output[offset : offset + split_at])


def _fixture() -> dict[str, object]:
    return {
        "cases": [
            {
                "case_id": "synthetic-case-001",
                "source_text": "Mara says the gate is sealed.",
                "previous_context": [],
                "glossary": [
                    {
                        "source": "Mara",
                        "target": "마라",
                        "entry_type": "CHARACTER",
                    }
                ],
                "stage1_items": [
                    {
                        "item_id": "fixture-owned-id",
                        "kind": "word",
                        "surface_text": "sealed",
                        "meaning": "봉인된",
                    }
                ],
            }
        ]
    }


def _contains_key(value: object, target: str) -> bool:
    if isinstance(value, dict):
        return target in value or any(_contains_key(child, target) for child in value.values())
    if isinstance(value, list):
        return any(_contains_key(child, target) for child in value)
    return False


def test_schema_compatibility_reuses_codec_contract_without_mutating_it() -> None:
    original = PydanticStructuredOutputCodec.stage1_json_schema()

    compatible = schema_without_max_length(original)

    assert _contains_key(original, "maxLength")
    assert not _contains_key(compatible, "maxLength")
    assert _contains_key(compatible, "minLength")
    assert _contains_key(compatible, "maxItems")


def test_actual_evaluator_with_canonical_glossary_streams_both_stages_and_repairs() -> None:
    clock = ManualClock()

    def output_for(request: ChatCompletionRequest) -> str:
        if request.correlation.stage is TranslationStage.STAGE_1:
            return json.dumps(
                {
                    "regions": [
                        {
                            "translation": "문은 봉인되어 있다.",
                            "items": [
                                {
                                    "item_id": "i1",
                                    "kind": "word",
                                    "surface_text": "sealed",
                                    "meaning": "봉인된",
                                }
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            )
        explanation = (
            "첫 문장. 둘째 문장. 셋째 문장."
            if request.repair_attempt == 0
            else "이 문맥에서는 봉인되어 있다는 뜻이다."
        )
        return json.dumps(
            {
                "details": [
                    {
                        "item_id": "i1",
                        "surface_text": "sealed",
                        "explanation": explanation,
                        "related_items": [],
                    }
                ]
            },
            ensure_ascii=False,
        )

    provider = ScriptedActualProvider(clock, output_for)

    evaluation = evaluate_actual_model_cases(
        _fixture(),
        provider,
        case_limit=1,
        monotonic=clock,
    )

    case = evaluation.cases[0]
    assert case.case_id == "synthetic-case-001"
    assert case.stage1.status == "COMMITTED"
    assert case.stage1.attempts == 1
    assert case.stage1.first_delta_ms == pytest.approx(50.0)
    assert case.stage2.status == "COMMITTED"
    assert case.stage2.attempts == 2
    assert case.stage2.first_delta_ms == pytest.approx(50.0)
    assert evaluation.invalid_overlay_commits == 0
    assert evaluation.invalid_database_commits == 0
    assert len(provider.requests) == 3
    stage1_correlation = provider.requests[0].correlation
    stage2_correlation = provider.requests[1].correlation
    assert stage1_correlation.stage is TranslationStage.STAGE_1
    assert stage2_correlation.stage is TranslationStage.STAGE_2
    assert stage1_correlation.request_id != stage2_correlation.request_id
    assert stage1_correlation.capture_group_id == stage2_correlation.capture_group_id
    assert stage1_correlation.session_id == stage2_correlation.session_id
    assert [
        (region.region_id, region.sentence_id)
        for region in stage1_correlation.regions
    ] == [
        (region.region_id, region.sentence_id)
        for region in stage2_correlation.regions
    ]
    assert all(not _contains_key(request.json_schema, "maxLength") for request in provider.requests)
    stage1_item_properties = provider.requests[0].json_schema["$defs"][
        "_Stage1ItemModel"
    ]["properties"]
    assert stage1_item_properties["item_id"]["enum"] == ["i1"]
    assert stage1_item_properties["surface_text"]["enum"] == ["sealed"]
    stage1_items = provider.requests[0].json_schema["$defs"][
        "_Stage1RegionModel"
    ]["properties"]["items"]
    assert stage1_items["maxItems"] == 1
    assert stage1_items["items"]["oneOf"][0]["properties"]["item_id"]["enum"] == [
        "i1"
    ]
    assert provider.requests[0].json_schema["properties"]["regions"]["maxItems"] == 1
    stage2_details = provider.requests[1].json_schema["properties"]["details"]
    assert stage2_details["minItems"] == stage2_details["maxItems"] == 1
    stage2_locked = stage2_details["items"]["oneOf"][0]["properties"]
    assert stage2_locked["item_id"]["enum"] == ["i1"]
    assert stage2_locked["surface_text"]["enum"] == ["sealed"]
    assert stage2_locked["related_items"]["maxItems"] == 0
    assert "1. sealed (word)" in provider.requests[0].messages[1].content
    assert "region_id" not in provider.requests[0].json_schema["$defs"][
        "_Stage1RegionModel"
    ]["properties"]
    for request in provider.requests:
        assert all(message.role.value != "assistant" for message in request.messages)
        for message in request.messages:
            with pytest.raises(json.JSONDecodeError):
                json.loads(message.content)
            assert "{" not in message.content
            assert "}" not in message.content
        assert all(
            app_id not in message.content
            for message in request.messages
            for app_id in ("synthetic-case-001", "r1", "i1")
        )
    all_message_text = "\n".join(
        message.content for request in provider.requests for message in request.messages
    )
    assert "literal ASCII character" not in all_message_text
    assert all(
        sum(
            message.content.count("one short complete Korean sentence")
            for message in request.messages
        )
        == (1 if request.correlation.stage is TranslationStage.STAGE_2 else 0)
        for request in provider.requests
    )
    aggregate = evaluation.aggregate()
    assert aggregate["complete_case_first_pass_successes"] == 0
    assert aggregate["complete_case_after_repair_successes"] == 1
    assert aggregate["synthetic_structured_threshold_eligible"] is False


def test_final_invalid_never_commits_and_skips_stage2() -> None:
    clock = ManualClock()
    provider = ScriptedActualProvider(clock, lambda request: '{"unexpected":true}')

    evaluation = evaluate_actual_model_cases(
        _fixture(),
        provider,
        case_limit=1,
        monotonic=clock,
    )

    case = evaluation.cases[0]
    assert case.stage1.status == "INVALID"
    assert case.stage1.attempts == 2
    assert case.stage2.status == "SKIPPED_STAGE1_FAILED"
    assert case.stage2.attempts == 0
    assert evaluation.invalid_overlay_commits == 0
    assert evaluation.invalid_database_commits == 0
    assert len(provider.requests) == 2


def test_report_marks_synthetic_candidate_seeded_limits_and_omits_raw_artifacts() -> None:
    evaluation = Phase5ActualEvaluation(
        cases=(
            CaseRunEvidence(
                case_id="synthetic-case-001",
                stage1=StageRunEvidence("COMMITTED", 1, 10.0, 20.0),
                stage2=StageRunEvidence("COMMITTED", 1, 11.0, 21.0),
            ),
        ),
        invalid_overlay_commits=0,
        invalid_database_commits=0,
    )

    report = build_report(
        evaluation,
        input_path=Path("tests/fixtures/dialogues.json"),
        endpoint="http://127.0.0.1:18080/v1/chat/completions",
        model="game-translator-eeve-10.8b",
        started_at_utc=datetime(2026, 8, 18, tzinfo=UTC),
        elapsed_seconds=1.0,
        preflight={"health_ready": True, "model_alias_verified": True},
    )

    assert report["model_inference"] is True
    assert report["actual_game_fixture"] is False
    assert report["translation_rubric_evaluated"] is False
    assert report["item_selection_quality_evaluated"] is False
    assert report["related_expression_generation_evaluated"] is False
    assert report["phase_5_full_gate"] == "NOT_EVALUATED"
    assert report["privacy"] == {
        "raw_prompts_persisted": False,
        "raw_responses_persisted": False,
        "per_case_fields": ["case_id", "status", "timing", "attempts"],
    }
    assert set(report["cases"][0]) == {"case_id", "stage1", "stage2"}
    assert set(report["cases"][0]["stage1"]) == {
        "status",
        "attempts",
        "first_delta_ms",
        "total_ms",
    }
    assert "--model" in report["llama_server"]["arguments"]
