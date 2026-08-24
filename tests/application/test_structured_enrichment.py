from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import replace

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from game_translator.application.ports.translation import (
    ChatGenerationOptions,
    ChatMessage,
)
from game_translator.application.structured_enrichment import (
    SafeStructuredRepairFactory,
    StructuredEnrichmentWorkFactory,
    build_prompt_preview,
)
from game_translator.application.translation_validation import (
    Stage1ValidationContext,
    Stage2ValidationContext,
    TranslationValidationError,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
)
from game_translator.domain.context import ContextSelection, ContextSentence
from game_translator.domain.glossary import (
    GLOSSARY_NORMALIZATION_VERSION,
    GlossaryEntry,
    GlossaryEntryType,
    GlossarySelection,
)
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import OcrRegion
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.translation_settings import PromptProfile
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)

REGION_ID = "11111111-1111-4111-8111-111111111111"
SOURCE = "Astra, take the lantern and give up."
TRANSLATION = "등불을 가져가고 포기해."
APP_IDS = (
    REGION_ID,
    "fast-request-secret",
    "capture-secret",
    "session-secret",
    "sentence-secret",
    "stage1-request-secret",
    "stage2-request-secret",
    "item-alpha",
    "item-beta",
    "item-gamma",
    "item-delta",
    "glossary-secret",
    "profile-secret",
    "entry-astra-secret",
    "entry-lantern-secret",
)


def _region() -> OcrRegion:
    return OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 1),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _glossary_selection() -> GlossarySelection:
    return GlossarySelection(
        glossary_id="glossary-secret",
        profile_id="profile-secret",
        version=3,
        normalization_version=GLOSSARY_NORMALIZATION_VERSION,
        entries=(
            GlossaryEntry(
                entry_id="entry-astra-secret",
                source="Astra",
                target="아스트라",
                entry_type=GlossaryEntryType.PROPER_NOUN,
            ),
            GlossaryEntry(
                entry_id="entry-lantern-secret",
                source="lantern",
                target="등불",
                entry_type=GlossaryEntryType.ITEM,
            ),
        ),
        fingerprint="a" * 64,
    )


def _fast_result() -> DefaultRegionTranslationResult:
    correlation = TranslationCorrelation(
        request_id="fast-request-secret",
        capture_group_id="capture-secret",
        session_id="session-secret",
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation(
                REGION_ID,
                "sentence-secret",
            ),
        ),
    )
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=correlation,
        source_text=SOURCE,
        translation=TRANSLATION,
        mean_confidence=0.99,
        glossary_selection=_glossary_selection(),
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=0.1,
            stage1_ai_ms=0.2,
            total_stage1_ms=0.3,
        ),
    )


def _context_selection() -> ContextSelection:
    return ContextSelection(
        profile_id="profile-secret",
        session_id="session-secret",
        entries=(
            ContextSentence(
                profile_id="profile-secret",
                session_id="session-secret",
                capture_group_id="previous-capture-secret",
                region_id="previous-region-secret",
                sentence_id="previous-sentence-secret",
                region_type=RegionType.DIALOGUE,
                source_text="The gate was locked.",
                translation="문은 잠겨 있었다.",
                observed_at_ns=1,
            ),
        ),
        context_hash="b" * 64,
        estimated_tokens=12,
        generation=3,
        include_previous_translation=True,
    )
def _factory() -> StructuredEnrichmentWorkFactory:
    item_ids: Iterator[str] = iter(APP_IDS[7:11])
    request_ids = iter(("stage1-request-secret", "stage2-request-secret"))
    return StructuredEnrichmentWorkFactory(
        PydanticStructuredOutputCodec(),
        item_id_factory=lambda: next(item_ids),
        request_id_factory=lambda: next(request_ids),
        generation_options=ChatGenerationOptions(
            temperature=0,
            max_new_tokens=512,
        ),
    )


def test_profile_custom_prompts_are_system_only_and_follow_stage_lineage() -> None:
    prompt = PromptProfile(
        "99999999-9999-4999-8999-999999999999",
        "학습 Prompt",
        4,
        "초급 표현을 우선해 주세요.",
        "문법 차이를 간단히 설명해 주세요.",
    )
    item_ids = iter(APP_IDS[7:11])
    request_ids = iter(("stage1-request-secret", "stage2-request-secret"))
    factory = StructuredEnrichmentWorkFactory(
        PydanticStructuredOutputCodec(),
        item_id_factory=lambda: next(item_ids),
        request_id_factory=lambda: next(request_ids),
        prompt_profile_provider=lambda _region: prompt,
        generation_options_provider=lambda _region: ChatGenerationOptions(
            temperature=0.2,
            max_new_tokens=700,
        ),
    )

    stage1 = factory.build_stage1(_region(), _fast_result())
    stage2 = factory.build_stage2(stage1, _stage1_result())
    assert stage2 is not None
    assert stage1.prompt_profile == stage2.prompt_profile == prompt
    assert "초급 표현" in stage1.request.messages[0].content
    assert "문법 차이" not in stage1.request.messages[0].content
    assert "문법 차이" in stage2.request.messages[0].content
    assert stage1.request.messages[-1].content.startswith("Source sentence:")
    assert stage1.request.generation_options == ChatGenerationOptions(0.2, 700)
    preview = build_prompt_preview(prompt)
    assert "초급 표현" in preview.stage1_system
    assert "문법 차이" in preview.stage2_system
    assert "secret" not in preview.stage1_system.casefold()


def _assert_plain_messages_only(messages: tuple[ChatMessage, ...]) -> str:
    contents = "\n".join(message.content for message in messages)
    for message in messages:
        content = message.content
        assert "{" not in content
        assert "}" not in content
        with pytest.raises(json.JSONDecodeError):
            json.loads(content)
    for app_id in APP_IDS:
        assert app_id not in contents
    return contents


def _mapping(value: object) -> Mapping[str, object]:
    assert isinstance(value, Mapping)
    return value


def _stage1_result() -> Stage1Result:
    return Stage1Result(
        regions=(
            Stage1RegionResult(
                region_id=REGION_ID,
                translation=TRANSLATION,
                items=(
                    Stage1Item(
                        item_id="item-alpha",
                        kind=LearningItemKind.WORD,
                        surface_text="lantern",
                        meaning="등불",
                    ),
                    Stage1Item(
                        item_id="item-beta",
                        kind=LearningItemKind.EXPRESSION,
                        surface_text="give up",
                        meaning="포기하다",
                    ),
                ),
            ),
        ),
    )


def test_stage1_uses_plain_fast_text_and_keeps_app_ids_in_schema_only() -> None:
    codec = PydanticStructuredOutputCodec()
    factory = _factory()

    work = factory.build_stage1(_region(), _fast_result())

    assert isinstance(work.context, Stage1ValidationContext)
    assert work.context.correlation is work.request.correlation
    assert work.context.regions[0].region_id == REGION_ID
    assert work.context.regions[0].source_text == SOURCE
    assert work.context.regions[0].item_limit == 4
    assert work.context.regions[0].expected_translation == TRANSLATION
    assert work.context.proper_noun_glossary == ("Astra",)
    correlated = work.correlation.regions[0]
    assert correlated.region_id == REGION_ID
    assert correlated.sentence_id == "sentence-secret"
    assert correlated.item_ids == APP_IDS[7:11]
    assert work.correlation.capture_group_id == "capture-secret"
    assert work.correlation.session_id == "session-secret"
    assert work.request.generation_options == ChatGenerationOptions(
        temperature=0,
        max_new_tokens=512,
    )
    assert work.request.glossary_provenance is not None
    assert work.request.glossary_provenance.glossary_id == "glossary-secret"
    assert work.request.glossary_provenance.profile_id == "profile-secret"
    assert work.request.glossary_provenance.selection_fingerprint == "a" * 64

    message_text = _assert_plain_messages_only(work.request.messages)
    assert SOURCE in message_text
    assert TRANSLATION in message_text
    assert "zero to four" in message_text
    assert "아스트라" not in message_text

    schema = _mapping(work.request.json_schema)
    Draft202012Validator.check_schema(schema)
    schema_text = json.dumps(schema, ensure_ascii=False)
    for item_id in APP_IDS[7:11]:
        assert item_id in schema_text
    for app_id in APP_IDS[:7] + APP_IDS[11:]:
        assert app_id not in schema_text
    item_properties = _mapping(
        _mapping(_mapping(schema["$defs"])["_Stage1ItemModel"])["properties"]
    )
    assert _mapping(item_properties["item_id"])["enum"] == list(APP_IDS[7:11])
    region_properties = _mapping(
        _mapping(_mapping(schema["$defs"])["_Stage1RegionModel"])["properties"]
    )
    items_schema = _mapping(region_properties["items"])
    assert items_schema["minItems"] == 0
    assert items_schema["maxItems"] == 4
    assert items_schema["uniqueItems"] is True
    assert _mapping(region_properties["translation"])["enum"] == [TRANSLATION]
    assert _mapping(_mapping(schema["properties"])["regions"])["maxItems"] == 1
    assert "maxLength" in _mapping(item_properties["surface_text"])
    assert (
        "enum"
        not in codec.stage1_json_schema()["$defs"]["_Stage1ItemModel"]["properties"]["item_id"]
    )

    validator = Draft202012Validator(schema)
    validator.validate({"regions": [{"translation": TRANSLATION, "items": []}]})
    four_items = [
        {
            "item_id": item_id,
            "kind": "word",
            "surface_text": f"word-{index}",
            "meaning": "뜻",
        }
        for index, item_id in enumerate(APP_IDS[7:11], start=1)
    ]
    validator.validate({"regions": [{"translation": TRANSLATION, "items": four_items}]})
    with pytest.raises(ValidationError):
        validator.validate(
            {
                "regions": [
                    {
                        "translation": TRANSLATION,
                        "items": [
                            *four_items,
                            {
                                "item_id": "item-extra",
                                "kind": "word",
                                "surface_text": "extra",
                                "meaning": "추가",
                            },
                        ],
                    }
                ]
            }
        )
    with pytest.raises(ValidationError):
        validator.validate(
            {
                "regions": [
                    {
                        "translation": TRANSLATION,
                        "items": [
                            {
                                "item_id": "item-extra",
                                "kind": "word",
                                "surface_text": "lantern",
                                "meaning": "등불",
                            }
                        ],
                    }
                ]
            }
        )


def test_stage1_preserves_exact_context_without_exposing_local_provenance() -> None:
    selection = _context_selection()

    work = _factory().build_stage1(
        _region(),
        _fast_result(),
        selection,
    )

    message_text = _assert_plain_messages_only(work.request.messages)
    assert "The gate was locked." in message_text
    assert "문은 잠겨 있었다." in message_text
    for private_value in (
        selection.profile_id,
        selection.session_id,
        selection.context_hash,
        selection.entries[0].capture_group_id,
        selection.entries[0].region_id,
        selection.entries[0].sentence_id,
    ):
        assert private_value not in message_text
    provenance = work.request.context_provenance
    assert provenance is not None
    assert provenance.profile_id == selection.profile_id
    assert provenance.session_id == selection.session_id
    assert provenance.context_hash == selection.context_hash
    assert provenance.generation == selection.generation

    stage2 = _factory().build_stage2(work, _stage1_result())
    assert stage2 is not None
    assert stage2.request.context_provenance is provenance
    assert stage2.context_selection is selection
    stage2_message_text = _assert_plain_messages_only(stage2.request.messages)
    assert "The gate was locked." in stage2_message_text
    assert "문은 잠겨 있었다." in stage2_message_text
    for private_value in (
        selection.profile_id,
        selection.session_id,
        selection.context_hash,
        selection.entries[0].capture_group_id,
        selection.entries[0].region_id,
        selection.entries[0].sentence_id,
    ):
        assert private_value not in stage2_message_text

    with pytest.raises(ValueError, match="fast-result session"):
        _factory().build_stage1(
            _region(),
            _fast_result(),
            replace(selection, session_id="different-session", entries=()),
        )
def test_stage2_locks_each_validated_item_pair_and_preserves_lineage() -> None:
    factory = _factory()
    stage1_work = factory.build_stage1(_region(), _fast_result())
    stage1 = _stage1_result()

    work = factory.build_stage2(stage1_work, stage1)

    assert work is not None
    assert isinstance(work.context, Stage2ValidationContext)
    assert work.context.correlation is work.request.correlation
    assert work.context.stage1_correlation is stage1_work.correlation
    assert work.context.stage1 is stage1
    assert work.context.proper_noun_glossary == ("Astra",)
    assert work.correlation.request_id == "stage2-request-secret"
    assert work.correlation.capture_group_id == stage1_work.correlation.capture_group_id
    assert work.correlation.session_id == stage1_work.correlation.session_id
    assert work.correlation.regions == (
        RegionSentenceCorrelation(
            REGION_ID,
            "sentence-secret",
            ("item-alpha", "item-beta"),
        ),
    )
    assert work.request.glossary_provenance is stage1_work.request.glossary_provenance
    assert work.request.context_provenance is stage1_work.request.context_provenance

    message_text = _assert_plain_messages_only(work.request.messages)
    assert SOURCE in message_text
    assert TRANSLATION in message_text
    assert "lantern" in message_text
    assert "등불" in message_text
    assert "give up" in message_text
    assert "포기하다" in message_text

    schema = _mapping(work.request.json_schema)
    Draft202012Validator.check_schema(schema)
    schema_text = json.dumps(schema, ensure_ascii=False)
    assert "item-alpha" in schema_text
    assert "item-beta" in schema_text
    for app_id in APP_IDS[:7] + APP_IDS[9:]:
        assert app_id not in schema_text
    details = _mapping(_mapping(schema["properties"])["details"])
    assert details["minItems"] == 2
    assert details["maxItems"] == 2
    assert details["uniqueItems"] is True
    one_of = _mapping(details["items"])["oneOf"]
    assert isinstance(one_of, list)
    assert len(one_of) == 2
    locked_pairs: list[tuple[object, object]] = []
    for branch in one_of:
        properties = _mapping(_mapping(branch)["properties"])
        locked_pairs.append(
            (
                _mapping(properties["item_id"])["enum"],
                _mapping(properties["surface_text"])["enum"],
            )
        )
        related_items = _mapping(properties["related_items"])
        assert related_items["minItems"] == 0
        assert related_items["maxItems"] == 2
        assert related_items["uniqueItems"] is True
        assert "maxLength" in _mapping(properties["explanation"])
    assert locked_pairs == [
        (["item-alpha"], ["lantern"]),
        (["item-beta"], ["give up"]),
    ]

    valid_details = [
        {
            "item_id": "item-alpha",
            "surface_text": "lantern",
            "explanation": "등불을 뜻한다.",
            "related_items": [],
        },
        {
            "item_id": "item-beta",
            "surface_text": "give up",
            "explanation": "포기한다는 뜻이다.",
            "related_items": [
                {
                    "surface_text": "quit",
                    "meaning": "그만두다",
                    "relation": "NEAR_SYNONYM",
                    "difference": "행동 중단을 더 직접적으로 나타낸다.",
                }
            ],
        },
    ]
    validator = Draft202012Validator(schema)
    validator.validate({"details": valid_details})
    crossed_pair = [dict(detail) for detail in valid_details]
    crossed_pair[0]["surface_text"] = "give up"
    with pytest.raises(ValidationError):
        validator.validate({"details": crossed_pair})
    too_many_related = [dict(detail) for detail in valid_details]
    too_many_related[0]["related_items"] = [
        {
            "surface_text": f"related-{index}",
            "meaning": "관련",
            "relation": "NEAR_SYNONYM",
            "difference": "차이가 있다.",
        }
        for index in range(3)
    ]
    with pytest.raises(ValidationError):
        validator.validate({"details": too_many_related})


def test_stage2_skips_empty_items_and_refuses_unvalidated_stage1() -> None:
    factory = _factory()
    stage1_work = factory.build_stage1(_region(), _fast_result())
    empty = Stage1Result((Stage1RegionResult(REGION_ID, TRANSLATION, ()),))
    assert factory.build_stage2(stage1_work, empty) is None

    invalid = Stage1Result(
        (
            Stage1RegionResult(
                REGION_ID,
                TRANSLATION,
                (
                    Stage1Item(
                        "item-alpha",
                        LearningItemKind.WORD,
                        "Astra",
                        "아스트라",
                    ),
                ),
            ),
        )
    )
    with pytest.raises(TranslationValidationError):
        factory.build_stage2(stage1_work, invalid)

    wrong_translation = Stage1Result(
        (Stage1RegionResult(REGION_ID, "검증되지 않은 번역", ()),)
    )
    with pytest.raises(TranslationValidationError, match="app-confirmed translation"):
        factory.build_stage2(stage1_work, wrong_translation)


def test_safe_repair_preserves_contract_without_resending_raw_output() -> None:
    stage1_work = _factory().build_stage1(_region(), _fast_result())
    original = stage1_work.request
    raw_secret = '{"untrusted":"RAW_MODEL_SECRET"}'
    error_secret = "VALIDATION_DIAGNOSTIC_SECRET"

    repaired = SafeStructuredRepairFactory().build(
        original,
        invalid_output=raw_secret,
        validation_errors=(error_secret,),
    )

    assert repaired.correlation is original.correlation
    assert repaired.json_schema is original.json_schema
    assert repaired.generation_options is original.generation_options
    assert repaired.glossary_provenance is original.glossary_provenance
    assert repaired.context_provenance is original.context_provenance
    assert repaired.messages[:-1] == original.messages
    assert repaired.repair_attempt == 1
    all_message_text = "\n".join(message.content for message in repaired.messages)
    assert "RAW_MODEL_SECRET" not in all_message_text
    assert raw_secret not in all_message_text
    assert error_secret not in all_message_text
    assert "previous response did not pass validation" in repaired.messages[-1].content
    assert "{" not in repaired.messages[-1].content
    assert "}" not in repaired.messages[-1].content
