from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from game_translator.domain.models import RelatedRelation


class TranslationError(RuntimeError):
    """Base error for structured translation processing."""


class StructuredOutputError(TranslationError):
    """A completed model response could not be decoded into a stage result."""

    def __init__(self, message: str) -> None:
        if not isinstance(message, str):
            raise TypeError("message must be a string.")
        if not message.strip():
            raise ValueError("message must not be empty.")
        self.detail = message
        super().__init__(message)


class StreamCorrelationError(TranslationError):
    """A stream delta was attributed to a different request."""


class TranslationStage(StrEnum):
    STAGE_1 = "STAGE_1"
    STAGE_2 = "STAGE_2"


class LearningItemKind(StrEnum):
    WORD = "word"
    EXPRESSION = "expression"


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty.")
    return value


def _text_tuple(value: object, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise TypeError(f"{field_name} must be a tuple.")
    return tuple(_required_text(item, field_name) for item in value)


@dataclass(frozen=True, slots=True)
class RegionSentenceCorrelation:
    region_id: str
    sentence_id: str
    item_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _required_text(self.region_id, "region_id")
        _required_text(self.sentence_id, "sentence_id")
        item_ids = _text_tuple(self.item_ids, "item_ids")
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("item_ids must be unique within a region.")


@dataclass(frozen=True, slots=True)
class TranslationCorrelation:
    request_id: str
    capture_group_id: str
    session_id: str
    stage: TranslationStage
    regions: tuple[RegionSentenceCorrelation, ...]

    def __post_init__(self) -> None:
        _required_text(self.request_id, "request_id")
        _required_text(self.capture_group_id, "capture_group_id")
        _required_text(self.session_id, "session_id")
        if not isinstance(self.stage, TranslationStage):
            raise TypeError("stage must be TranslationStage.")
        if not isinstance(self.regions, tuple) or not self.regions:
            raise ValueError("regions must be a non-empty tuple.")
        if any(not isinstance(region, RegionSentenceCorrelation) for region in self.regions):
            raise TypeError("regions must contain RegionSentenceCorrelation values.")
        region_ids = [region.region_id for region in self.regions]
        sentence_ids = [region.sentence_id for region in self.regions]
        if len(region_ids) != len(set(region_ids)):
            raise ValueError("correlation region_id values must be unique.")
        if len(sentence_ids) != len(set(sentence_ids)):
            raise ValueError("correlation sentence_id values must be unique.")
        item_ids = [item_id for region in self.regions for item_id in region.item_ids]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("correlation item_ids must be globally unique.")


@dataclass(frozen=True, slots=True)
class TextDelta:
    correlation: TranslationCorrelation
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        _required_text(self.text, "text")


@dataclass(frozen=True, slots=True)
class Stage1Item:
    item_id: str
    kind: LearningItemKind
    surface_text: str
    meaning: str

    def __post_init__(self) -> None:
        _required_text(self.item_id, "item_id")
        if not isinstance(self.kind, LearningItemKind):
            raise TypeError("kind must be LearningItemKind.")
        _required_text(self.surface_text, "surface_text")
        _required_text(self.meaning, "meaning")


@dataclass(frozen=True, slots=True)
class Stage1RegionResult:
    region_id: str
    translation: str
    items: tuple[Stage1Item, ...]

    def __post_init__(self) -> None:
        _required_text(self.region_id, "region_id")
        _required_text(self.translation, "translation")
        if not isinstance(self.items, tuple) or any(
            not isinstance(item, Stage1Item) for item in self.items
        ):
            raise TypeError("items must be a tuple of Stage1Item values.")


@dataclass(frozen=True, slots=True)
class Stage1Result:
    regions: tuple[Stage1RegionResult, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.regions, tuple) or any(
            not isinstance(region, Stage1RegionResult) for region in self.regions
        ):
            raise TypeError("regions must be a tuple of Stage1RegionResult values.")


@dataclass(frozen=True, slots=True)
class RelatedItem:
    surface_text: str
    meaning: str
    relation: RelatedRelation
    difference: str

    def __post_init__(self) -> None:
        _required_text(self.surface_text, "surface_text")
        _required_text(self.meaning, "meaning")
        if not isinstance(self.relation, RelatedRelation):
            raise TypeError("relation must be RelatedRelation.")
        _required_text(self.difference, "difference")


@dataclass(frozen=True, slots=True)
class Stage2Detail:
    item_id: str
    surface_text: str
    explanation: str
    related_items: tuple[RelatedItem, ...]

    def __post_init__(self) -> None:
        _required_text(self.item_id, "item_id")
        _required_text(self.surface_text, "surface_text")
        _required_text(self.explanation, "explanation")
        if not isinstance(self.related_items, tuple) or any(
            not isinstance(item, RelatedItem) for item in self.related_items
        ):
            raise TypeError("related_items must be a tuple of RelatedItem values.")


@dataclass(frozen=True, slots=True)
class Stage2Result:
    details: tuple[Stage2Detail, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.details, tuple) or any(
            not isinstance(detail, Stage2Detail) for detail in self.details
        ):
            raise TypeError("details must be a tuple of Stage2Detail values.")


TranslationResult = Stage1Result | Stage2Result


__all__ = [
    "LearningItemKind",
    "RegionSentenceCorrelation",
    "RelatedItem",
    "Stage1Item",
    "Stage1RegionResult",
    "Stage1Result",
    "Stage2Detail",
    "Stage2Result",
    "StreamCorrelationError",
    "StructuredOutputError",
    "TextDelta",
    "TranslationCorrelation",
    "TranslationError",
    "TranslationResult",
    "TranslationStage",
]
