from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from game_translator.domain.models import GameWindow
from game_translator.domain.overlay import OverlayMode, OverlaySettings, ScreenRect
from game_translator.domain.profile import GameProfile
from game_translator.domain.translation import (
    Stage1Item,
    Stage2Detail,
    TranslationCorrelation,
)

_TEXT_MAX_CHARS = 16_384
_NAME_MAX_CHARS = 200
_SURFACE_MAX_CHARS = 300
_MEANING_MAX_CHARS = 200
_EXPLANATION_MAX_CHARS = 500


def _plain_text(value: object, field_name: str, *, maximum: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value or value != value.strip():
        raise ValueError(f"{field_name} must be non-empty without surrounding whitespace.")
    if len(value) > maximum:
        raise ValueError(f"{field_name} exceeds the size limit.")
    if any(
        unicodedata.category(character).startswith("C")
        and character not in "\t\r\n"
        for character in value
    ):
        raise ValueError(f"{field_name} contains a control character.")
    return value


@dataclass(frozen=True, slots=True)
class OverlayTranslationCard:
    correlation: TranslationCorrelation
    region_name: str
    source_text: str
    translation: str
    provisional: bool = False
    stage1_items: tuple[Stage1Item, ...] = ()
    stage2_details: tuple[Stage2Detail, ...] = ()
    marked_unknown_item_ids: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        _plain_text(self.region_name, "region_name", maximum=_NAME_MAX_CHARS)
        _plain_text(self.source_text, "source_text", maximum=_TEXT_MAX_CHARS)
        _plain_text(self.translation, "translation", maximum=_TEXT_MAX_CHARS)
        if not isinstance(self.provisional, bool):
            raise TypeError("provisional must be a boolean.")
        if len(self.correlation.regions) != 1:
            raise ValueError("an overlay card requires one correlated region.")
        if not isinstance(self.stage1_items, tuple) or any(
            not isinstance(item, Stage1Item) for item in self.stage1_items
        ):
            raise TypeError("stage1_items must contain Stage1Item values.")
        if not isinstance(self.stage2_details, tuple) or any(
            not isinstance(detail, Stage2Detail) for detail in self.stage2_details
        ):
            raise TypeError("stage2_details must contain Stage2Detail values.")
        if not isinstance(self.marked_unknown_item_ids, frozenset) or any(
            not isinstance(item_id, str)
            for item_id in self.marked_unknown_item_ids
        ):
            raise TypeError("marked_unknown_item_ids must be a frozenset of strings.")

        item_ids = tuple(item.item_id for item in self.stage1_items)
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("stage1_items must have unique item IDs.")
        surface_keys = tuple(
            _normalized_text_key(item.surface_text) for item in self.stage1_items
        )
        if len(surface_keys) != len(set(surface_keys)):
            raise ValueError("stage1_items must have unique surface text.")
        correlated_item_ids = set(self.correlation.regions[0].item_ids)
        if not correlated_item_ids and (self.stage1_items or self.stage2_details):
            raise ValueError(
                "an overlay card without correlated item IDs cannot carry enrichment."
            )
        if correlated_item_ids and not set(item_ids).issubset(correlated_item_ids):
            raise ValueError("stage1 item IDs must belong to the card correlation.")
        if not self.marked_unknown_item_ids.issubset(item_ids):
            raise ValueError("marked unknown items must belong to the Stage 1 card.")
        for item in self.stage1_items:
            _plain_text(
                item.surface_text,
                "stage1 surface_text",
                maximum=_SURFACE_MAX_CHARS,
            )
            _plain_text(
                item.meaning,
                "stage1 meaning",
                maximum=_MEANING_MAX_CHARS,
            )

        detail_ids = tuple(detail.item_id for detail in self.stage2_details)
        if len(detail_ids) != len(set(detail_ids)):
            raise ValueError("stage2_details must have unique item IDs.")
        if self.stage2_details and set(detail_ids) != set(item_ids):
            raise ValueError("stage2_details must match every Stage 1 item ID exactly.")
        if self.stage2_details and set(detail_ids) != correlated_item_ids:
            raise ValueError(
                "stage2 detail IDs must match the card correlation exactly."
            )
        items_by_id = {item.item_id: item for item in self.stage1_items}
        for detail in self.stage2_details:
            item = items_by_id.get(detail.item_id)
            if item is None or detail.surface_text != item.surface_text:
                raise ValueError(
                    "stage2 detail ID and surface text must match its Stage 1 item."
                )
            _plain_text(
                detail.explanation,
                "stage2 explanation",
                maximum=_EXPLANATION_MAX_CHARS,
            )

    @property
    def region_id(self) -> str:
        return self.correlation.regions[0].region_id


def _normalized_text_key(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True, slots=True)
class OverlayTarget:
    """Immutable Profile/window revision used to reject late overlay updates."""

    profile_id: str
    profile_updated_at: datetime
    window_id: int
    process_id: int
    client_x: int
    client_y: int
    client_width: int
    client_height: int
    dpi: int

    def __post_init__(self) -> None:
        if not isinstance(self.profile_id, str):
            raise TypeError("profile_id must be a string UUID.")
        try:
            parsed_profile_id = UUID(self.profile_id)
        except (AttributeError, ValueError):
            raise ValueError("profile_id must be a canonical UUID.") from None
        if parsed_profile_id.int == 0 or str(parsed_profile_id) != self.profile_id:
            raise ValueError("profile_id must be a non-nil canonical UUID.")
        if not isinstance(self.profile_updated_at, datetime):
            raise TypeError("profile_updated_at must be a datetime.")
        offset = self.profile_updated_at.utcoffset()
        if offset is None or offset != timedelta(0):
            raise ValueError("profile_updated_at must be timezone-aware UTC.")
        for value, field_name in (
            (self.window_id, "window_id"),
            (self.process_id, "process_id"),
            (self.client_x, "client_x"),
            (self.client_y, "client_y"),
            (self.client_width, "client_width"),
            (self.client_height, "client_height"),
            (self.dpi, "dpi"),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{field_name} must be an integer.")
            if field_name not in {"client_x", "client_y"} and value <= 0:
                raise ValueError(f"{field_name} must be positive.")
        object.__setattr__(
            self,
            "profile_updated_at",
            self.profile_updated_at.astimezone(UTC),
        )

    @classmethod
    def from_live(cls, profile: GameProfile, window: GameWindow) -> OverlayTarget:
        if not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        if not isinstance(window, GameWindow):
            raise TypeError("window must be GameWindow.")
        return cls(
            profile_id=profile.id,
            profile_updated_at=profile.updated_at,
            window_id=window.window_id,
            process_id=window.process_id,
            client_x=window.client_x,
            client_y=window.client_y,
            client_width=window.client_width,
            client_height=window.client_height,
            dpi=window.dpi,
        )

    def is_current(
        self,
        profile: GameProfile | None,
        window: GameWindow | None,
    ) -> bool:
        return (
            profile is not None
            and self.matches_window(window)
            and profile.id == self.profile_id
            and profile.updated_at == self.profile_updated_at
        )

    def matches_window(self, window: GameWindow | None) -> bool:
        return (
            window is not None
            and not window.minimized
            and window.window_id == self.window_id
            and window.process_id == self.process_id
            and window.client_x == self.client_x
            and window.client_y == self.client_y
            and window.client_width == self.client_width
            and window.client_height == self.client_height
            and window.dpi == self.dpi
        )


@dataclass(frozen=True, slots=True)
class OverlayView:
    settings: OverlaySettings
    target: OverlayTarget
    cards: tuple[OverlayTranslationCard, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.settings, OverlaySettings):
            raise TypeError("settings must be OverlaySettings.")
        if not isinstance(self.target, OverlayTarget):
            raise TypeError("target must be OverlayTarget.")
        if self.settings.profile_id != self.target.profile_id:
            raise ValueError("overlay settings and target must belong to one Profile.")
        if not isinstance(self.cards, tuple) or any(
            not isinstance(card, OverlayTranslationCard) for card in self.cards
        ):
            raise TypeError("cards must contain OverlayTranslationCard values.")
        region_ids = tuple(card.region_id for card in self.cards)
        if len(region_ids) != len(set(region_ids)):
            raise ValueError("overlay cards must have unique Region IDs.")


def overlay_screen_rect(
    window: GameWindow,
    settings: OverlaySettings,
) -> ScreenRect:
    if not isinstance(window, GameWindow):
        raise TypeError("window must be GameWindow.")
    if not isinstance(settings, OverlaySettings):
        raise TypeError("settings must be OverlaySettings.")
    rect = settings.rect
    left = window.client_x + math.floor(rect.x * window.client_width)
    top = window.client_y + math.floor(rect.y * window.client_height)
    right = window.client_x + math.ceil(
        (rect.x + rect.width) * window.client_width
    )
    bottom = window.client_y + math.ceil(
        (rect.y + rect.height) * window.client_height
    )
    return ScreenRect(
        x=left,
        y=top,
        width=max(1, right - left),
        height=max(1, bottom - top),
    )


def next_overlay_mode(mode: OverlayMode) -> OverlayMode:
    if not isinstance(mode, OverlayMode):
        raise TypeError("mode must be OverlayMode.")
    if mode is OverlayMode.DISABLED:
        return OverlayMode.VISIBLE
    if mode is OverlayMode.HIDDEN:
        return OverlayMode.VISIBLE
    return OverlayMode.HIDDEN


def next_interaction_mode(mode: OverlayMode) -> OverlayMode:
    if not isinstance(mode, OverlayMode):
        raise TypeError("mode must be OverlayMode.")
    if mode in (OverlayMode.DISABLED, OverlayMode.HIDDEN):
        return mode
    if mode is OverlayMode.VISIBLE:
        return OverlayMode.INTERACTIVE
    return OverlayMode.VISIBLE


__all__ = [
    "OverlayTarget",
    "OverlayTranslationCard",
    "OverlayView",
    "next_interaction_mode",
    "next_overlay_mode",
    "overlay_screen_rect",
]
