from dataclasses import FrozenInstanceError

import pytest

from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    RelatedItem,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    StructuredOutputError,
    TextDelta,
    TranslationCorrelation,
    TranslationStage,
)


def _correlation(stage: TranslationStage = TranslationStage.STAGE_1):
    return TranslationCorrelation(
        request_id="request-1",
        capture_group_id="capture-1",
        session_id="session-1",
        stage=stage,
        regions=(
            RegionSentenceCorrelation(
                "dialogue",
                "sentence-1",
                ("item-1", "item-2"),
            ),
        ),
    )


def test_translation_models_are_immutable_and_preserve_app_owned_ids() -> None:
    correlation = _correlation()
    item = Stage1Item("item-1", LearningItemKind.EXPRESSION, "give up", "포기하다")
    result = Stage1Result((Stage1RegionResult("dialogue", "포기하지 마.", (item,)),))

    assert correlation.regions[0].item_ids == ("item-1", "item-2")
    assert result.regions[0].items == (item,)
    with pytest.raises(FrozenInstanceError):
        item.meaning = "변경"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("request_id", " ", ValueError),
        ("capture_group_id", 1, TypeError),
        ("session_id", "", ValueError),
        ("stage", "STAGE_1", TypeError),
    ],
)
def test_correlation_rejects_invalid_identity_fields(field, value, error) -> None:
    values = {
        "request_id": "request-1",
        "capture_group_id": "capture-1",
        "session_id": "session-1",
        "stage": TranslationStage.STAGE_1,
        "regions": (RegionSentenceCorrelation("dialogue", "sentence-1"),),
    }
    values[field] = value

    with pytest.raises(error):
        TranslationCorrelation(**values)


def test_correlation_rejects_duplicate_region_sentence_and_item_ids() -> None:
    with pytest.raises(ValueError, match="region_id"):
        TranslationCorrelation(
            "request",
            "capture",
            "session",
            TranslationStage.STAGE_1,
            (
                RegionSentenceCorrelation("same", "sentence-1"),
                RegionSentenceCorrelation("same", "sentence-2"),
            ),
        )
    with pytest.raises(ValueError, match="sentence_id"):
        TranslationCorrelation(
            "request",
            "capture",
            "session",
            TranslationStage.STAGE_1,
            (
                RegionSentenceCorrelation("one", "same"),
                RegionSentenceCorrelation("two", "same"),
            ),
        )
    with pytest.raises(ValueError, match="globally unique"):
        TranslationCorrelation(
            "request",
            "capture",
            "session",
            TranslationStage.STAGE_1,
            (
                RegionSentenceCorrelation("one", "sentence-1", ("item",)),
                RegionSentenceCorrelation("two", "sentence-2", ("item",)),
            ),
        )


def test_region_correlation_requires_tuple_and_unique_item_ids() -> None:
    with pytest.raises(TypeError, match="item_ids must be a tuple"):
        RegionSentenceCorrelation("region", "sentence", ["item"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unique"):
        RegionSentenceCorrelation("region", "sentence", ("item", "item"))


def test_text_delta_is_correlated_and_non_empty() -> None:
    delta = TextDelta(_correlation(), "{")
    assert delta.text == "{"
    with pytest.raises(ValueError, match="must not be empty"):
        TextDelta(_correlation(), " ")


def test_stage_two_models_are_immutable_and_use_relation_enum() -> None:
    related = RelatedItem(
        "stop trying",
        "시도를 그만두다",
        RelatedRelation.ALTERNATIVE_EXPRESSION,
        "행동 중단을 더 직접적으로 나타낸다.",
    )
    detail = Stage2Detail(
        "item-1",
        "give up",
        "이 문맥에서는 포기하다는 뜻이다.",
        (related,),
    )
    result = Stage2Result((detail,))

    assert result.details[0].related_items == (related,)
    with pytest.raises(TypeError, match="relation"):
        RelatedItem("x", "뜻", "NEAR_SYNONYM", "차이가 있다.")  # type: ignore[arg-type]


def test_stage_result_collections_must_be_tuples_of_expected_models() -> None:
    with pytest.raises(TypeError, match="regions"):
        Stage1Result([])  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="details"):
        Stage2Result((object(),))  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="items"):
        Stage1RegionResult("region", "번역", [])  # type: ignore[arg-type]


def test_structured_output_error_exposes_safe_detail() -> None:
    error = StructuredOutputError("stage1 schema mismatch")
    assert error.detail == "stage1 schema mismatch"
    with pytest.raises(ValueError, match="must not be empty"):
        StructuredOutputError(" ")
