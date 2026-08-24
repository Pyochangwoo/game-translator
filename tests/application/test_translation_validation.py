from dataclasses import replace

import pytest

from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
    Stage2ValidationContext,
    TranslationValidationError,
    _sentence_count,
    validate_stage1,
    validate_stage2,
)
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
    TranslationCorrelation,
    TranslationStage,
)


def _correlation(
    stage: TranslationStage,
    *,
    item_ids: tuple[str, ...] = ("item-1", "item-2"),
) -> TranslationCorrelation:
    return TranslationCorrelation(
        "request-1",
        "capture-1",
        "session-1",
        stage,
        (RegionSentenceCorrelation("dialogue", "sentence-1", item_ids),),
    )


def _stage1_result(items: tuple[Stage1Item, ...] | None = None) -> Stage1Result:
    if items is None:
        items = (
            Stage1Item("item-1", LearningItemKind.WORD, "sealed", "봉쇄했다"),
            Stage1Item(
                "item-2",
                LearningItemKind.EXPRESSION,
                "before dawn",
                "동이 트기 전에",
            ),
        )
    return Stage1Result(
        (
            Stage1RegionResult(
                "dialogue",
                "관리인들이 동이 트기 전에 터널을 봉쇄했다.",
                items,
            ),
        )
    )


def _stage1_context(
    *,
    source: str = "The wardens sealed the tunnel before dawn.",
    item_ids: tuple[str, ...] = ("item-1", "item-2"),
    item_limit: int = 4,
    expected_translation: str | None = None,
    proper: tuple[str, ...] = (),
) -> Stage1ValidationContext:
    return Stage1ValidationContext(
        _correlation(TranslationStage.STAGE_1, item_ids=item_ids),
        (
            Stage1RegionInput(
                "dialogue",
                source,
                item_limit,
                expected_translation,
            ),
        ),
        proper,
    )


def _related(
    surface: str = "closed off",
    *,
    difference: str = "통행을 막은 결과를 더 직접적으로 나타낸다.",
) -> RelatedItem:
    return RelatedItem(
        surface,
        "차단했다",
        RelatedRelation.ALTERNATIVE_EXPRESSION,
        difference,
    )


def _stage2_result(
    details: tuple[Stage2Detail, ...] | None = None,
) -> Stage2Result:
    if details is None:
        details = (
            Stage2Detail(
                "item-1",
                "sealed",
                "이 문맥에서는 터널을 봉쇄했다는 뜻이다.",
                (_related(),),
            ),
            Stage2Detail(
                "item-2",
                "before dawn",
                "시간이 동이 트기 전임을 나타낸다. 사건의 시점을 강조한다.",
                (),
            ),
        )
    return Stage2Result(details)


def _stage2_context(
    *,
    stage1: Stage1Result | None = None,
    proper: tuple[str, ...] = (),
) -> Stage2ValidationContext:
    stage1 = stage1 or _stage1_result()
    item_ids = tuple(item.item_id for region in stage1.regions for item in region.items)
    stage1_correlation = replace(
        _correlation(
            TranslationStage.STAGE_1,
            item_ids=(*item_ids, "unused-candidate"),
        ),
        request_id="stage1-request",
    )
    return Stage2ValidationContext(
        _correlation(TranslationStage.STAGE_2, item_ids=item_ids),
        stage1_correlation,
        stage1,
        proper,
    )


def test_valid_stage1_accepts_zero_items_and_four_item_boundary() -> None:
    validate_stage1(_stage1_result(()), _stage1_context(item_ids=()))
    items = (
        Stage1Item("i1", LearningItemKind.WORD, "wardens", "관리인들"),
        Stage1Item("i2", LearningItemKind.WORD, "sealed", "봉쇄했다"),
        Stage1Item("i3", LearningItemKind.WORD, "tunnel", "터널"),
        Stage1Item(
            "i4", LearningItemKind.EXPRESSION, "before dawn", "동이 트기 전에"
        ),
    )
    validate_stage1(
        _stage1_result(items),
        _stage1_context(item_ids=("i1", "i2", "i3", "i4")),
    )


def test_stage1_requires_exact_requested_regions() -> None:
    wrong = Stage1Result((Stage1RegionResult("choice", "선택지", ()),))
    with pytest.raises(TranslationValidationError, match="match exactly"):
        validate_stage1(wrong, _stage1_context())


def test_stage1_accepts_exact_app_confirmed_translation() -> None:
    validate_stage1(
        _stage1_result(),
        _stage1_context(
            expected_translation="관리인들이 동이 트기 전에 터널을 봉쇄했다."
        ),
    )


def test_stage1_rejects_translation_that_differs_from_app_confirmation() -> None:
    with pytest.raises(TranslationValidationError, match="app-confirmed translation"):
        validate_stage1(
            _stage1_result(),
            _stage1_context(expected_translation="이미 확정된 번역이다."),
        )


def test_stage1_rejects_item_budget_and_non_app_ids() -> None:
    items = tuple(
        Stage1Item(f"item-{index}", LearningItemKind.WORD, "sealed", "봉쇄했다")
        for index in range(5)
    )
    with pytest.raises(TranslationValidationError) as caught:
        validate_stage1(_stage1_result(items), _stage1_context(item_ids=("item-0",)))
    assert "exceeds limit 4" in str(caught.value)
    assert "not allocated by the app" in str(caught.value)


def test_stage1_rejects_duplicate_ids_and_normalized_surfaces() -> None:
    items = (
        Stage1Item("item-1", LearningItemKind.WORD, "sealed", "봉쇄했다"),
        Stage1Item(
            "item-1",
            LearningItemKind.WORD,
            "\uff33\uff25\uff21\uff2c\uff25\uff24",
            "봉인했다",
        ),
    )
    with pytest.raises(TranslationValidationError) as caught:
        validate_stage1(_stage1_result(items), _stage1_context())
    assert "duplicate item_id" in str(caught.value)
    assert "duplicate surface_text" in str(caught.value)


def test_stage1_lexical_span_uses_nfkc_and_word_boundaries() -> None:
    full_width = Stage1Item(
        "item-1",
        LearningItemKind.EXPRESSION,
        "\uff22\uff25\uff26\uff2f\uff32\uff25 \uff24\uff21\uff37\uff2e",
        "동트기 전",
    )
    validate_stage1(
        _stage1_result((full_width,)),
        _stage1_context(item_ids=("item-1",)),
    )
    partial = Stage1Item("item-1", LearningItemKind.WORD, "seal", "봉쇄")
    with pytest.raises(TranslationValidationError, match="lexical span"):
        validate_stage1(
            _stage1_result((partial,)),
            _stage1_context(item_ids=("item-1",)),
        )


def test_stage1_excludes_proper_noun_glossary_entries() -> None:
    item = Stage1Item("item-1", LearningItemKind.WORD, "Wardens", "관리인들")
    with pytest.raises(TranslationValidationError, match="proper-noun"):
        validate_stage1(
            _stage1_result((item,)),
            _stage1_context(item_ids=("item-1",), proper=("wardens",)),
        )


def test_stage1_excludes_compound_surface_containing_proper_noun() -> None:
    item = Stage1Item(
        "item-1",
        LearningItemKind.EXPRESSION,
        "Astra Grove trail",
        "아스트라 숲길",
    )
    with pytest.raises(TranslationValidationError, match="proper-noun"):
        validate_stage1(
            _stage1_result((item,)),
            _stage1_context(
                source="Follow the Astra Grove trail.",
                item_ids=("item-1",),
                proper=("astra grove",),
            ),
        )


def test_validation_contexts_reject_wrong_stage_and_region_contract() -> None:
    with pytest.raises(ValueError, match="STAGE_1"):
        Stage1ValidationContext(
            _correlation(TranslationStage.STAGE_2),
            (Stage1RegionInput("dialogue", "Text."),),
        )
    with pytest.raises(ValueError, match="match the correlation"):
        Stage1ValidationContext(
            _correlation(TranslationStage.STAGE_1),
            (Stage1RegionInput("other", "Text."),),
        )
    with pytest.raises(ValueError, match="stage1_correlation must use STAGE_1"):
        Stage2ValidationContext(
            _correlation(TranslationStage.STAGE_2),
            _correlation(TranslationStage.STAGE_2),
            _stage1_result(),
        )


def test_valid_stage2_requires_exact_correlation_and_mapping() -> None:
    validate_stage2(_stage2_result(), _stage2_context())
    bad_context = Stage2ValidationContext(
        _correlation(TranslationStage.STAGE_2, item_ids=("item-1",)),
        _correlation(TranslationStage.STAGE_1),
        _stage1_result(),
    )
    with pytest.raises(TranslationValidationError, match="item IDs must match"):
        validate_stage2(_stage2_result(), bad_context)


@pytest.mark.parametrize(
    ("field_name", "expected_message"),
    [
        ("capture_group_id", "capture_group_id"),
        ("session_id", "session_id"),
    ],
)
def test_stage2_context_rejects_parent_capture_or_session_mismatch(
    field_name: str,
    expected_message: str,
) -> None:
    parent = _correlation(TranslationStage.STAGE_1)
    current = replace(
        _correlation(TranslationStage.STAGE_2),
        **{field_name: f"wrong-{field_name}"},
    )

    with pytest.raises(ValueError, match=expected_message):
        Stage2ValidationContext(current, parent, _stage1_result())


@pytest.mark.parametrize(
    "changed_region",
    [
        RegionSentenceCorrelation(
            "other-region",
            "sentence-1",
            ("item-1", "item-2"),
        ),
        RegionSentenceCorrelation(
            "dialogue",
            "other-sentence",
            ("item-1", "item-2"),
        ),
    ],
)
def test_stage2_context_rejects_parent_region_or_sentence_mismatch(
    changed_region: RegionSentenceCorrelation,
) -> None:
    parent = _correlation(TranslationStage.STAGE_1)
    current = replace(
        _correlation(TranslationStage.STAGE_2),
        regions=(changed_region,),
    )

    with pytest.raises(ValueError, match="ordered region/sentence lineage"):
        Stage2ValidationContext(current, parent, _stage1_result())


def test_stage2_context_rejects_reordered_parent_lineage() -> None:
    parent_regions = (
        RegionSentenceCorrelation("dialogue", "sentence-1", ("item-1",)),
        RegionSentenceCorrelation("choice", "sentence-2", ("item-2",)),
    )
    current_regions = (
        RegionSentenceCorrelation("choice", "sentence-2", ("item-2",)),
        RegionSentenceCorrelation("dialogue", "sentence-1", ("item-1",)),
    )
    parent = replace(
        _correlation(TranslationStage.STAGE_1),
        regions=parent_regions,
    )
    current = replace(
        _correlation(TranslationStage.STAGE_2),
        regions=current_regions,
    )

    with pytest.raises(ValueError, match="ordered region/sentence lineage"):
        Stage2ValidationContext(current, parent, _stage1_result())


@pytest.mark.parametrize("mode", ["missing", "extra", "duplicate"])
def test_stage2_requires_each_stage1_item_exactly_once(mode: str) -> None:
    first = _stage2_result().details[0]
    if mode == "missing":
        details = (first,)
    elif mode == "extra":
        details = (
            *_stage2_result().details,
            Stage2Detail("extra", "other", "설명이다.", ()),
        )
    else:
        details = (first, first)
    with pytest.raises(TranslationValidationError, match="exactly one detail"):
        validate_stage2(Stage2Result(details), _stage2_context())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", 0),
        ("  \n\t", 0),
        ("문장 종결 부호가 없다", 1),
        ("한 문장이다.", 1),
        ("첫 문장이다. 둘째 문장이다!", 2),
        ("첫 문장이다。 둘째 문장이다\uff01", 2),
        ("첫 문장\n둘째 문장", 2),
        ("첫 문장이다. 둘째 문장이다! 셋째 문장인가?", 3),
        ("첫 문장\n둘째 문장\n셋째 문장", 3),
    ],
)
def test_sentence_count_accepts_unterminated_clauses_and_counts_boundaries(
    text: str,
    expected: int,
) -> None:
    assert _sentence_count(text) == expected


def test_stage2_accepts_punctuation_free_single_clause_text() -> None:
    first, second = _stage2_result().details
    punctuation_free = replace(
        first,
        explanation="문장 종결 부호가 없다",
        related_items=(_related(difference="차이를 설명하지 못함"),),
    )

    validate_stage2(Stage2Result((punctuation_free, second)), _stage2_context())


def test_stage2_rejects_surface_mismatch() -> None:
    first, second = _stage2_result().details
    invalid_first = replace(first, surface_text="seal")

    with pytest.raises(TranslationValidationError) as caught:
        validate_stage2(Stage2Result((invalid_first, second)), _stage2_context())
    message = str(caught.value)
    assert "must match Stage 1" in message


def test_stage2_rejects_three_explanation_sentences_and_two_difference_sentences() -> None:
    first, second = _stage2_result().details
    invalid_first = replace(
        first,
        explanation="첫 문장이다. 둘째 문장이다! 셋째 문장인가?",
        related_items=(
            _related(difference="첫 차이다. 둘째 차이다."),
        ),
    )

    with pytest.raises(TranslationValidationError) as caught:
        validate_stage2(Stage2Result((invalid_first, second)), _stage2_context())
    message = str(caught.value)
    assert "one or two sentences" in message
    assert "exactly one sentence" in message


def test_stage2_rejects_three_duplicate_same_and_proper_related_items() -> None:
    first, second = _stage2_result().details
    invalid_first = replace(
        first,
        related_items=(
            _related("sealed"),
            _related("Zeroth"),
            _related("zeroth"),
        ),
    )
    with pytest.raises(TranslationValidationError) as caught:
        validate_stage2(
            Stage2Result((invalid_first, second)),
            _stage2_context(proper=("Zeroth",)),
        )
    message = str(caught.value)
    assert "exceeds limit 2" in message
    assert "related surface must differ" in message
    assert "duplicate surface_text" in message
    assert "proper-noun" in message


def test_stage2_excludes_related_surface_containing_proper_noun() -> None:
    first, second = _stage2_result().details
    invalid_first = replace(first, related_items=(_related("Mara's signal"),))

    with pytest.raises(TranslationValidationError, match="proper-noun"):
        validate_stage2(
            Stage2Result((invalid_first, second)),
            _stage2_context(proper=("Mara",)),
        )
