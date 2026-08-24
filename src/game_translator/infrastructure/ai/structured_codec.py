from __future__ import annotations

import json
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypeVar

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import (
    LearningItemKind,
    RelatedItem,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    StructuredOutputError,
)

_ENTITY_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"
EntityId = Annotated[
    str,
    StringConstraints(strict=True, min_length=1, max_length=128, pattern=_ENTITY_PATTERN),
]
ShortText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=300)]
MeaningText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=200)]
ExplanationText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=500)]
TranslationText = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=4000)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        frozen=True,
    )


class _Stage1ItemModel(_StrictModel):
    item_id: EntityId
    kind: Literal["word", "expression"]
    surface_text: ShortText
    meaning: MeaningText

    @field_validator("surface_text", "meaning")
    @classmethod
    def _reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value


class _Stage1RegionModel(_StrictModel):
    translation: TranslationText
    items: list[_Stage1ItemModel] = Field(max_length=4)

    @field_validator("translation")
    @classmethod
    def _reject_blank_translation(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("translation must not be blank")
        return value

    @model_validator(mode="after")
    def _require_unique_item_ids(self) -> _Stage1RegionModel:
        item_ids = [item.item_id for item in self.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("item_id values must be unique")
        return self


class _Stage1ResultModel(_StrictModel):
    regions: list[_Stage1RegionModel] = Field(min_length=1)

    @model_validator(mode="after")
    def _require_unique_item_ids(self) -> _Stage1ResultModel:
        item_ids = [item.item_id for region in self.regions for item in region.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("item_id values must be globally unique")
        return self


class _RelatedItemModel(_StrictModel):
    surface_text: ShortText
    meaning: MeaningText
    relation: Literal["NEAR_SYNONYM", "ALTERNATIVE_EXPRESSION"]
    difference: ExplanationText

    @field_validator("surface_text", "meaning", "difference")
    @classmethod
    def _reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value


class _Stage2DetailModel(_StrictModel):
    item_id: EntityId
    surface_text: ShortText
    explanation: ExplanationText
    related_items: list[_RelatedItemModel] = Field(max_length=2)

    @field_validator("surface_text", "explanation")
    @classmethod
    def _reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value

    @model_validator(mode="after")
    def _require_unique_related_items(self) -> _Stage2DetailModel:
        identities = [
            (item.surface_text, item.meaning, item.relation, item.difference)
            for item in self.related_items
        ]
        if len(identities) != len(set(identities)):
            raise ValueError("related_items must be unique")
        return self


class _Stage2ResultModel(_StrictModel):
    details: list[_Stage2DetailModel]

    @model_validator(mode="after")
    def _require_unique_item_ids(self) -> _Stage2ResultModel:
        item_ids = [detail.item_id for detail in self.details]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("item_id values must be unique")
        return self


class _DuplicateJsonKey(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    del value
    raise ValueError("non-finite JSON numbers are not allowed")


def _decode_json(text: str, *, stage_name: str) -> object:
    if not isinstance(text, str):
        raise StructuredOutputError(f"{stage_name} output must be text.")
    try:
        return json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except _DuplicateJsonKey:
        raise StructuredOutputError(f"{stage_name} output contains duplicate JSON keys.") from None
    except (json.JSONDecodeError, UnicodeError, ValueError, RecursionError):
        raise StructuredOutputError(f"{stage_name} output is not strict JSON.") from None


ModelT = TypeVar("ModelT", bound=BaseModel)
ResultT = TypeVar("ResultT")


def _parse_model(
    text: str,
    *,
    stage_name: str,
    model_type: type[ModelT],
    convert: Callable[[ModelT], ResultT],
) -> ResultT:
    decoded = _decode_json(text, stage_name=stage_name)
    try:
        model = model_type.model_validate(decoded)
        return convert(model)
    except (ValidationError, TypeError, ValueError):
        raise StructuredOutputError(f"{stage_name} output failed schema validation.") from None


def _to_stage1(
    model: _Stage1ResultModel,
    region_ids: tuple[str, ...],
) -> Stage1Result:
    return Stage1Result(
        regions=tuple(
            Stage1RegionResult(
                region_id=region_id,
                translation=region.translation,
                items=tuple(
                    Stage1Item(
                        item_id=item.item_id,
                        kind=LearningItemKind(item.kind),
                        surface_text=item.surface_text,
                        meaning=item.meaning,
                    )
                    for item in region.items
                ),
            )
            for region_id, region in zip(region_ids, model.regions, strict=True)
        )
    )


def _validated_region_ids(value: object) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise TypeError("region_ids must be a tuple.")
    if not value:
        raise ValueError("region_ids must be a non-empty tuple.")
    if any(not isinstance(region_id, str) for region_id in value):
        raise TypeError("region_ids must contain strings.")
    if any(not region_id.strip() for region_id in value):
        raise ValueError("region_ids must not contain empty values.")
    if len(value) != len(set(value)):
        raise ValueError("region_ids must be unique.")
    return value


def _to_stage2(model: _Stage2ResultModel) -> Stage2Result:
    return Stage2Result(
        details=tuple(
            Stage2Detail(
                item_id=detail.item_id,
                surface_text=detail.surface_text,
                explanation=detail.explanation,
                related_items=tuple(
                    RelatedItem(
                        surface_text=item.surface_text,
                        meaning=item.meaning,
                        relation=RelatedRelation(item.relation),
                        difference=item.difference,
                    )
                    for item in detail.related_items
                ),
            )
            for detail in model.details
        )
    )


class PydanticStructuredOutputCodec:
    """Decode strict Stage 1/2 JSON without leaking invalid model output."""

    def parse_stage1(
        self,
        text: str,
        *,
        region_ids: tuple[str, ...],
    ) -> Stage1Result:
        app_region_ids = _validated_region_ids(region_ids)
        model = _parse_model(
            text,
            stage_name="Stage 1",
            model_type=_Stage1ResultModel,
            convert=lambda value: value,
        )
        if len(model.regions) != len(app_region_ids):
            raise StructuredOutputError(
                "Stage 1 output region count did not match the request."
            )
        return _to_stage1(model, app_region_ids)

    def parse_stage2(self, text: str) -> Stage2Result:
        return _parse_model(
            text,
            stage_name="Stage 2",
            model_type=_Stage2ResultModel,
            convert=_to_stage2,
        )

    @staticmethod
    def stage1_json_schema() -> dict[str, Any]:
        return _Stage1ResultModel.model_json_schema(mode="validation")

    @staticmethod
    def stage2_json_schema() -> dict[str, Any]:
        return _Stage2ResultModel.model_json_schema(mode="validation")


__all__ = ["PydanticStructuredOutputCodec"]
