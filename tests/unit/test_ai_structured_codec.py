from __future__ import annotations

import json

import pytest

from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import (
    LearningItemKind,
    Stage1Result,
    Stage2Result,
    StructuredOutputError,
)
from game_translator.infrastructure.ai.structured_codec import (
    PydanticStructuredOutputCodec,
)


def _stage1_payload() -> dict[str, object]:
    return {
        "regions": [
            {
                "translation": "달빛 길은 오늘 밤 봉쇄됐어.",
                "items": [
                    {
                        "item_id": "item-1",
                        "kind": "expression",
                        "surface_text": "sealed tonight",
                        "meaning": "오늘 밤 봉쇄된",
                    }
                ],
            }
        ]
    }


def _stage2_payload() -> dict[str, object]:
    return {
        "details": [
            {
                "item_id": "item-1",
                "surface_text": "sealed tonight",
                "explanation": "오늘 밤에는 통행할 수 없다는 의미다.",
                "related_items": [
                    {
                        "surface_text": "closed for the night",
                        "meaning": "밤 동안 폐쇄된",
                        "relation": "ALTERNATIVE_EXPRESSION",
                        "difference": "폐쇄 상태를 조금 더 일상적으로 표현한다.",
                    }
                ],
            }
        ]
    }


def test_codec_maps_strict_stage_results_to_immutable_domain_models() -> None:
    codec = PydanticStructuredOutputCodec()

    stage1 = codec.parse_stage1(
        json.dumps(_stage1_payload(), ensure_ascii=False),
        region_ids=("dialogue",),
    )
    stage2 = codec.parse_stage2(json.dumps(_stage2_payload(), ensure_ascii=False))

    assert isinstance(stage1, Stage1Result)
    assert stage1.regions[0].region_id == "dialogue"
    assert stage1.regions[0].items[0].kind is LearningItemKind.EXPRESSION
    assert stage1.regions[0].translation == "달빛 길은 오늘 밤 봉쇄됐어."
    assert isinstance(stage2, Stage2Result)
    assert stage2.details[0].related_items[0].relation is RelatedRelation.ALTERNATIVE_EXPRESSION


@pytest.mark.parametrize(
    ("parser_name", "payload"),
    [
        ("parse_stage1", {**_stage1_payload(), "unexpected": True}),
        (
            "parse_stage1",
            {
                "regions": [
                    {
                        **_stage1_payload()["regions"][0],
                        "items": [
                            {
                                **_stage1_payload()["regions"][0]["items"][0],
                                "kind": "phrase",
                            }
                        ],
                    }
                ]
            },
        ),
        ("parse_stage2", {"details": [{**_stage2_payload()["details"][0], "extra": 1}]}),
        ("parse_stage2", {"details": [{**_stage2_payload()["details"][0], "item_id": 1}]}),
    ],
)
def test_codec_rejects_extra_fields_and_wrong_strict_types(
    parser_name: str,
    payload: dict[str, object],
) -> None:
    parser = getattr(PydanticStructuredOutputCodec(), parser_name)

    with pytest.raises(StructuredOutputError, match="schema validation"):
        if parser_name == "parse_stage1":
            parser(json.dumps(payload, ensure_ascii=False), region_ids=("dialogue",))
        else:
            parser(json.dumps(payload, ensure_ascii=False))


@pytest.mark.parametrize(
    "text",
    [
        '{"regions": [], "regions": []}',
        '{"regions": [{"translation": NaN, "items": []}]}',
        '{"regions": [{"translation": Infinity, "items": []}]}',
        '{"regions":',
    ],
)
def test_codec_rejects_duplicate_keys_nonfinite_numbers_and_malformed_json(text: str) -> None:
    with pytest.raises(StructuredOutputError):
        PydanticStructuredOutputCodec().parse_stage1(text, region_ids=("r",))


def test_codec_enforces_item_limits_uniqueness_and_nonblank_text() -> None:
    payload = _stage1_payload()
    region = payload["regions"][0]
    item = region["items"][0]
    region["items"] = [{**item, "item_id": f"item-{index}"} for index in range(5)]

    with pytest.raises(StructuredOutputError):
        PydanticStructuredOutputCodec().parse_stage1(
            json.dumps(payload),
            region_ids=("dialogue",),
        )

    payload = _stage1_payload()
    payload["regions"][0]["translation"] = "   "
    with pytest.raises(StructuredOutputError):
        PydanticStructuredOutputCodec().parse_stage1(
            json.dumps(payload),
            region_ids=("dialogue",),
        )


def test_stage2_allows_more_than_four_details_for_multi_region_results() -> None:
    detail = _stage2_payload()["details"][0]
    payload = {
        "details": [
            {**detail, "item_id": f"item-{index}", "related_items": []}
            for index in range(8)
        ]
    }

    result = PydanticStructuredOutputCodec().parse_stage2(
        json.dumps(payload, ensure_ascii=False)
    )

    assert len(result.details) == 8


def test_codec_error_does_not_echo_invalid_output() -> None:
    secret = "PROMPT-SECRET-DO-NOT-LOG"

    with pytest.raises(StructuredOutputError) as captured:
        PydanticStructuredOutputCodec().parse_stage1(
            json.dumps({"regions": [], "unexpected": secret}),
            region_ids=("dialogue",),
        )

    assert secret not in str(captured.value)
    assert secret not in captured.value.detail


def test_generated_json_schemas_are_strict_and_stage_specific() -> None:
    codec = PydanticStructuredOutputCodec()
    stage1 = codec.stage1_json_schema()
    stage2 = codec.stage2_json_schema()

    assert stage1["additionalProperties"] is False
    assert stage2["additionalProperties"] is False
    assert set(stage1["required"]) == {"regions"}
    assert set(stage2["required"]) == {"details"}
    assert stage1 != stage2
    stage1_text = json.dumps(stage1, sort_keys=True)
    assert '"region_id"' not in stage1_text
    region_schemas = [
        definition
        for definition in stage1["$defs"].values()
        if definition.get("title") == "_Stage1RegionModel"
    ]
    assert len(region_schemas) == 1
    assert set(region_schemas[0]["properties"]) == {"translation", "items"}
    assert set(region_schemas[0]["required"]) == {"translation", "items"}

def test_stage1_codec_rebinds_multiple_app_region_ids_in_request_order() -> None:
    payload = {
        "regions": [
            {"translation": "첫 번째 번역.", "items": []},
            {"translation": "두 번째 번역.", "items": []},
        ]
    }

    result = PydanticStructuredOutputCodec().parse_stage1(
        json.dumps(payload, ensure_ascii=False),
        region_ids=("choice-secondary", "dialogue-primary"),
    )

    assert [region.region_id for region in result.regions] == [
        "choice-secondary",
        "dialogue-primary",
    ]
    assert [region.translation for region in result.regions] == [
        "첫 번째 번역.",
        "두 번째 번역.",
    ]


@pytest.mark.parametrize(
    ("region_count", "region_ids"),
    [
        (1, ("first", "second")),
        (2, ("only",)),
    ],
)
def test_stage1_codec_rejects_missing_or_excess_wire_regions(
    region_count: int,
    region_ids: tuple[str, ...],
) -> None:
    payload = {
        "regions": [
            {"translation": f"번역 {index}.", "items": []}
            for index in range(region_count)
        ]
    }

    with pytest.raises(StructuredOutputError, match="region count"):
        PydanticStructuredOutputCodec().parse_stage1(
            json.dumps(payload, ensure_ascii=False),
            region_ids=region_ids,
        )


def test_stage1_codec_strictly_rejects_model_supplied_region_id() -> None:
    payload = _stage1_payload()
    payload["regions"][0]["region_id"] = "model-controlled"

    with pytest.raises(StructuredOutputError, match="schema validation"):
        PydanticStructuredOutputCodec().parse_stage1(
            json.dumps(payload, ensure_ascii=False),
            region_ids=("app-controlled",),
        )


@pytest.mark.parametrize(
    "region_ids",
    [
        (),
        ("",),
        ("duplicate", "duplicate"),
    ],
)
def test_stage1_codec_rejects_invalid_app_region_ids(
    region_ids: tuple[str, ...],
) -> None:
    with pytest.raises(ValueError, match="region_ids"):
        PydanticStructuredOutputCodec().parse_stage1(
            json.dumps(_stage1_payload()),
            region_ids=region_ids,
        )


def test_stage1_codec_requires_region_ids_as_a_keyword_tuple() -> None:
    codec = PydanticStructuredOutputCodec()
    payload = json.dumps(_stage1_payload())

    with pytest.raises(TypeError, match="region_ids"):
        codec.parse_stage1(payload)  # type: ignore[call-arg]
    with pytest.raises(TypeError, match="tuple"):
        codec.parse_stage1(payload, region_ids=["dialogue"])  # type: ignore[arg-type]
