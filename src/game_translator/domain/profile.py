from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.text_source import (
    MelonDsEndpoint,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.window_matcher import WindowMatcher

_NAME_MAX_CHARS = 200
_MATCHER_TEXT_MAX_CHARS = 1_024
_OVERLAY_ANCHOR_MAX_CHARS = 64


def _canonical_uuid(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError(f"{field_name} must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError(f"{field_name} must be a non-nil canonical UUID.")
    return value


def _clean_text(value: object, field_name: str, *, maximum: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value or value != value.strip():
        raise ValueError(f"{field_name} must be non-empty without surrounding whitespace.")
    if len(value) > maximum:
        raise ValueError(f"{field_name} must not exceed {maximum} characters.")
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


def _utc_datetime(value: object, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime.")
    offset = value.utcoffset()
    if offset is None or offset != timedelta(0):
        raise ValueError(f"{field_name} must be timezone-aware UTC.")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class OcrRegion:
    id: str
    name: str
    region_type: RegionType
    rect: NormalizedRect
    enabled: bool
    is_additional_target: bool
    ocr_options: OcrRecognitionOptions
    context_enabled: bool
    overlay_anchor: str = "AUTO"
    text_source: RegionTextSource = field(default_factory=RegionTextSource)

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        _clean_text(self.name, "name", maximum=_NAME_MAX_CHARS)
        if not isinstance(self.region_type, RegionType):
            raise TypeError("region_type must be RegionType.")
        if not isinstance(self.rect, NormalizedRect):
            raise TypeError("rect must be NormalizedRect.")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")
        if not isinstance(self.is_additional_target, bool):
            raise TypeError("is_additional_target must be a boolean.")
        if not isinstance(self.ocr_options, OcrRecognitionOptions):
            raise TypeError("ocr_options must be OcrRecognitionOptions.")
        if not isinstance(self.context_enabled, bool):
            raise TypeError("context_enabled must be a boolean.")
        _clean_text(
            self.overlay_anchor,
            "overlay_anchor",
            maximum=_OVERLAY_ANCHOR_MAX_CHARS,
        )
        if not isinstance(self.text_source, RegionTextSource):
            raise TypeError("text_source must be RegionTextSource.")


@dataclass(frozen=True, slots=True)
class GameProfile:
    id: str
    game_id: str
    game_name: str
    name: str
    matcher: WindowMatcher
    default_region_id: str
    regions: tuple[OcrRegion, ...]
    created_at: datetime
    updated_at: datetime
    melon_ds_endpoint: MelonDsEndpoint | None = None
    auto_translation: AutoTranslationSettings = field(
        default_factory=AutoTranslationSettings
    )

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        _canonical_uuid(self.game_id, "game_id")
        _clean_text(self.game_name, "game_name", maximum=_NAME_MAX_CHARS)
        _clean_text(self.name, "name", maximum=_NAME_MAX_CHARS)
        if not isinstance(self.matcher, WindowMatcher):
            raise TypeError("matcher must be WindowMatcher.")
        _validate_matcher(self.matcher)
        _canonical_uuid(self.default_region_id, "default_region_id")
        if not isinstance(self.regions, tuple):
            raise TypeError("regions must be a tuple.")
        if any(not isinstance(region, OcrRegion) for region in self.regions):
            raise TypeError("regions must contain OcrRegion values.")
        _validate_region_identity(self.regions)
        if self.melon_ds_endpoint is not None and not isinstance(
            self.melon_ds_endpoint,
            MelonDsEndpoint,
        ):
            raise TypeError("melon_ds_endpoint must be MelonDsEndpoint or None.")
        if not isinstance(self.auto_translation, AutoTranslationSettings):
            raise TypeError("auto_translation must be AutoTranslationSettings.")
        uses_melon_ds = any(
            region.text_source.kind is TextSourceKind.MELONDS_GDB
            for region in self.regions
        )
        if self.melon_ds_endpoint is None and uses_melon_ds:
            raise ValueError("melonDS Regions require a Profile melonDS endpoint.")
        if (
            self.melon_ds_endpoint is not None
            and self.melon_ds_endpoint.expected_game_identity is None
        ):
            raise ValueError(
                "melonDS Regions require an exact four-character NDS game code."
            )

        default_region = next(
            (region for region in self.regions if region.id == self.default_region_id),
            None,
        )
        if default_region is None:
            raise ValueError("default_region_id must identify a region in this profile.")
        if not default_region.enabled:
            raise ValueError("The default region must be enabled.")
        if default_region.is_additional_target:
            raise ValueError("The default region cannot also be an additional target.")

        created_at = _utc_datetime(self.created_at, "created_at")
        updated_at = _utc_datetime(self.updated_at, "updated_at")
        if updated_at < created_at:
            raise ValueError("updated_at must not be earlier than created_at.")
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "updated_at", updated_at)

    @property
    def default_region(self) -> OcrRegion:
        return next(region for region in self.regions if region.id == self.default_region_id)

    @property
    def automatic_regions(self) -> tuple[OcrRegion, ...]:
        return (
            self.default_region,
            *(
                region
                for region in self.regions
                if region.id != self.default_region_id
                and region.enabled
                and region.is_additional_target
            ),
        )

    def region(self, region_id: str) -> OcrRegion | None:
        _canonical_uuid(region_id, "region_id")
        return next((region for region in self.regions if region.id == region_id), None)


def _validate_matcher(matcher: WindowMatcher) -> None:
    _clean_text(
        matcher.process_name,
        "matcher.process_name",
        maximum=_MATCHER_TEXT_MAX_CHARS,
    )
    _clean_text(
        matcher.window_class,
        "matcher.window_class",
        maximum=_MATCHER_TEXT_MAX_CHARS,
    )
    title_pattern = _clean_text(
        matcher.title_pattern,
        "matcher.title_pattern",
        maximum=_MATCHER_TEXT_MAX_CHARS,
    )
    try:
        re.compile(title_pattern, re.IGNORECASE)
    except re.error as error:
        raise ValueError("matcher.title_pattern must be a valid regular expression.") from error


def _validate_region_identity(regions: tuple[OcrRegion, ...]) -> None:
    ids = [region.id for region in regions]
    if len(ids) != len(set(ids)):
        raise ValueError("Region IDs must be unique within a profile.")
    normalized_names = [
        unicodedata.normalize("NFKC", region.name).casefold() for region in regions
    ]
    if len(normalized_names) != len(set(normalized_names)):
        raise ValueError("Region names must be unique within a profile.")


__all__ = ["GameProfile", "OcrRegion"]
