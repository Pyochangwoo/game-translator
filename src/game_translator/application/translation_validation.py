from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import (
    Stage1Result,
    Stage2Result,
    TranslationCorrelation,
    TranslationError,
    TranslationStage,
)

MAX_STAGE1_ITEMS = 4
MAX_RELATED_ITEMS = 2
PROPER_NOUN_ENTRY_TYPES = frozenset({"PROPER_NOUN", "CHARACTER", "LOCATION"})


class TranslationValidationError(TranslationError):
    def __init__(self, issues: tuple[str, ...]) -> None:
        if not isinstance(issues, tuple) or not issues:
            raise ValueError("issues must be a non-empty tuple.")
        if any(not isinstance(issue, str) or not issue.strip() for issue in issues):
            raise ValueError("issues must contain non-empty strings.")
        self.issues = issues
        super().__init__("; ".join(issues))


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty.")
    return value


def _proper_noun_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, tuple):
        raise TypeError("proper_noun_glossary must be a tuple.")
    terms = tuple(_required_text(term, "proper_noun_glossary") for term in value)
    keys = [_normalized_text_key(term) for term in terms]
    if len(keys) != len(set(keys)):
        raise ValueError("proper_noun_glossary must not contain duplicates.")
    return terms


@dataclass(frozen=True, slots=True)
class Stage1RegionInput:
    region_id: str
    source_text: str
    item_limit: int = MAX_STAGE1_ITEMS
    expected_translation: str | None = None

    def __post_init__(self) -> None:
        _required_text(self.region_id, "region_id")
        _required_text(self.source_text, "source_text")
        if isinstance(self.item_limit, bool) or not isinstance(self.item_limit, int):
            raise TypeError("item_limit must be an integer.")
        if not 0 <= self.item_limit <= MAX_STAGE1_ITEMS:
            raise ValueError(f"item_limit must be between 0 and {MAX_STAGE1_ITEMS}.")
        if self.expected_translation is not None:
            _required_text(self.expected_translation, "expected_translation")


@dataclass(frozen=True, slots=True)
class Stage1ValidationContext:
    correlation: TranslationCorrelation
    regions: tuple[Stage1RegionInput, ...]
    proper_noun_glossary: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if self.correlation.stage is not TranslationStage.STAGE_1:
            raise ValueError("Stage1ValidationContext requires a STAGE_1 correlation.")
        if not isinstance(self.regions, tuple) or not self.regions:
            raise ValueError("regions must be a non-empty tuple.")
        if any(not isinstance(region, Stage1RegionInput) for region in self.regions):
            raise TypeError("regions must contain Stage1RegionInput values.")
        context_ids = [region.region_id for region in self.regions]
        if len(context_ids) != len(set(context_ids)):
            raise ValueError("Stage 1 input region_id values must be unique.")
        correlation_ids = [region.region_id for region in self.correlation.regions]
        if set(context_ids) != set(correlation_ids):
            raise ValueError("Stage 1 input regions must match the correlation exactly.")
        for region in self.correlation.regions:
            if len(region.item_ids) > MAX_STAGE1_ITEMS:
                raise ValueError(
                    f"correlation region {region.region_id!r} has more than "
                    f"{MAX_STAGE1_ITEMS} candidate item IDs."
                )
        _proper_noun_tuple(self.proper_noun_glossary)


@dataclass(frozen=True, slots=True)
class Stage2ValidationContext:
    correlation: TranslationCorrelation
    stage1_correlation: TranslationCorrelation
    stage1: Stage1Result
    proper_noun_glossary: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if self.correlation.stage is not TranslationStage.STAGE_2:
            raise ValueError("Stage2ValidationContext requires a STAGE_2 correlation.")
        if not isinstance(self.stage1_correlation, TranslationCorrelation):
            raise TypeError("stage1_correlation must be TranslationCorrelation.")
        if self.stage1_correlation.stage is not TranslationStage.STAGE_1:
            raise ValueError("stage1_correlation must use STAGE_1.")
        if self.correlation.capture_group_id != self.stage1_correlation.capture_group_id:
            raise ValueError("Stage 2 capture_group_id must match Stage 1.")
        if self.correlation.session_id != self.stage1_correlation.session_id:
            raise ValueError("Stage 2 session_id must match Stage 1.")
        stage2_lineage = tuple(
            (region.region_id, region.sentence_id)
            for region in self.correlation.regions
        )
        stage1_lineage = tuple(
            (region.region_id, region.sentence_id)
            for region in self.stage1_correlation.regions
        )
        if stage2_lineage != stage1_lineage:
            raise ValueError(
                "Stage 2 ordered region/sentence lineage must match Stage 1."
            )
        if not isinstance(self.stage1, Stage1Result):
            raise TypeError("stage1 must be Stage1Result.")
        _proper_noun_tuple(self.proper_noun_glossary)


def _normalized_text_key(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def _contains_lexical_span(source: str, surface: str) -> bool:
    normalized_source = unicodedata.normalize("NFKC", source)
    normalized_surface = unicodedata.normalize("NFKC", surface)
    pattern = rf"(?<!\w){re.escape(normalized_surface)}(?!\w)"
    return re.search(pattern, normalized_source, flags=re.IGNORECASE) is not None


def _contains_proper_noun(text: str, proper_nouns: tuple[str, ...]) -> bool:
    normalized_text = _normalized_text_key(text)
    for proper_noun in proper_nouns:
        normalized_term = _normalized_text_key(proper_noun)
        pattern = rf"(?<!\w){re.escape(normalized_term)}(?!\w)"
        if re.search(pattern, normalized_text) is not None:
            return True
    return False


def _sentence_count(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    return sum(
        bool(segment.strip())
        for segment in re.split(r"[.!?\u3002\uff01\uff1f]+|[\r\n]+", stripped)
    )


def validate_stage1(
    result: Stage1Result,
    context: Stage1ValidationContext,
) -> None:
    if not isinstance(result, Stage1Result):
        raise TypeError("result must be Stage1Result.")
    if not isinstance(context, Stage1ValidationContext):
        raise TypeError("context must be Stage1ValidationContext.")

    issues: list[str] = []
    input_by_region = {region.region_id: region for region in context.regions}
    correlation_by_region = {
        region.region_id: region for region in context.correlation.regions
    }
    result_ids = [region.region_id for region in result.regions]
    expected_ids = set(input_by_region)
    if len(result_ids) != len(set(result_ids)):
        issues.append("stage1.regions: region_id values must be unique")
    if set(result_ids) != expected_ids or len(result_ids) != len(expected_ids):
        issues.append("stage1.regions: requested region IDs must match exactly")

    item_ids_seen: set[str] = set()
    for region in result.regions:
        region_input = input_by_region.get(region.region_id)
        correlation = correlation_by_region.get(region.region_id)
        if region_input is None or correlation is None:
            continue
        if (
            region_input.expected_translation is not None
            and region.translation != region_input.expected_translation
        ):
            issues.append(
                f"stage1.regions[{region.region_id}].translation: "
                "must match the app-confirmed translation exactly"
            )
        limit = min(MAX_STAGE1_ITEMS, region_input.item_limit)
        if len(region.items) > limit:
            issues.append(
                f"stage1.regions[{region.region_id}].items: exceeds limit {limit}"
            )
        surface_keys: set[str] = set()
        allowed_ids = set(correlation.item_ids)
        for item in region.items:
            if item.item_id in item_ids_seen:
                issues.append(f"stage1.items[{item.item_id}]: duplicate item_id")
            item_ids_seen.add(item.item_id)
            if item.item_id not in allowed_ids:
                issues.append(
                    f"stage1.items[{item.item_id}]: item_id was not allocated by the app"
                )
            surface_key = _normalized_text_key(item.surface_text)
            if surface_key in surface_keys:
                issues.append(
                    f"stage1.regions[{region.region_id}].items: duplicate surface_text"
                )
            surface_keys.add(surface_key)
            if not _contains_lexical_span(region_input.source_text, item.surface_text):
                issues.append(
                    f"stage1.items[{item.item_id}].surface_text: "
                    "must be an independent lexical span of the source"
                )
            if _contains_proper_noun(
                item.surface_text,
                context.proper_noun_glossary,
            ):
                issues.append(
                    f"stage1.items[{item.item_id}].surface_text: "
                    "proper-noun glossary entries are excluded"
                )
    if issues:
        raise TranslationValidationError(tuple(issues))


def validate_stage2(
    result: Stage2Result,
    context: Stage2ValidationContext,
) -> None:
    if not isinstance(result, Stage2Result):
        raise TypeError("result must be Stage2Result.")
    if not isinstance(context, Stage2ValidationContext):
        raise TypeError("context must be Stage2ValidationContext.")

    issues: list[str] = []
    stage1_regions = {region.region_id: region for region in context.stage1.regions}
    correlation_regions = {
        region.region_id: region for region in context.correlation.regions
    }
    if set(stage1_regions) != set(correlation_regions):
        issues.append("stage2.correlation: region IDs must match the Stage 1 result")
    for region_id, stage1_region in stage1_regions.items():
        correlation = correlation_regions.get(region_id)
        if correlation is None:
            continue
        stage1_ids = {item.item_id for item in stage1_region.items}
        if set(correlation.item_ids) != stage1_ids:
            issues.append(
                f"stage2.correlation[{region_id}]: item IDs must match Stage 1 exactly"
            )

    stage1_items = {
        item.item_id: item
        for region in context.stage1.regions
        for item in region.items
    }
    detail_ids = [detail.item_id for detail in result.details]
    if len(detail_ids) != len(set(detail_ids)):
        issues.append("stage2.details: item_id values must be unique")
    if set(detail_ids) != set(stage1_items) or len(detail_ids) != len(stage1_items):
        issues.append("stage2.details: every Stage 1 item must have exactly one detail")

    for detail in result.details:
        stage1_item = stage1_items.get(detail.item_id)
        if stage1_item is None:
            continue
        if detail.surface_text != stage1_item.surface_text:
            issues.append(
                f"stage2.details[{detail.item_id}].surface_text: must match Stage 1"
            )
        if _sentence_count(detail.explanation) not in {1, 2}:
            issues.append(
                f"stage2.details[{detail.item_id}].explanation: "
                "must contain one or two sentences"
            )
        if len(detail.related_items) > MAX_RELATED_ITEMS:
            issues.append(
                f"stage2.details[{detail.item_id}].related_items: "
                f"exceeds limit {MAX_RELATED_ITEMS}"
            )
        source_key = _normalized_text_key(detail.surface_text)
        related_keys: set[str] = set()
        for related in detail.related_items:
            related_key = _normalized_text_key(related.surface_text)
            if related_key in related_keys:
                issues.append(
                    f"stage2.details[{detail.item_id}].related_items: "
                    "duplicate surface_text"
                )
            related_keys.add(related_key)
            if related_key == source_key:
                issues.append(
                    f"stage2.details[{detail.item_id}].related_items: "
                    "related surface must differ from the source item"
                )
            if _contains_proper_noun(
                related.surface_text,
                context.proper_noun_glossary,
            ):
                issues.append(
                    f"stage2.details[{detail.item_id}].related_items: "
                    "proper-noun glossary entries are excluded"
                )
            if related.relation not in {
                RelatedRelation.NEAR_SYNONYM,
                RelatedRelation.ALTERNATIVE_EXPRESSION,
            }:
                issues.append(
                    f"stage2.details[{detail.item_id}].related_items: "
                    "relation is not allowed"
                )
            if _sentence_count(related.difference) != 1:
                issues.append(
                    f"stage2.details[{detail.item_id}].related_items.difference: "
                    "must contain exactly one sentence"
                )
    if issues:
        raise TranslationValidationError(tuple(issues))


__all__ = [
    "MAX_RELATED_ITEMS",
    "MAX_STAGE1_ITEMS",
    "PROPER_NOUN_ENTRY_TYPES",
    "Stage1RegionInput",
    "Stage1ValidationContext",
    "Stage2ValidationContext",
    "TranslationValidationError",
    "validate_stage1",
    "validate_stage2",
]
