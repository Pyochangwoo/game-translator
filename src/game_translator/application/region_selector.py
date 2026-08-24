from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from game_translator.application.hotkeys import EffectiveHotkeyRegistry
from game_translator.domain.profile import GameProfile, OcrRegion


class RegionSelectorAction(StrEnum):
    TRANSLATE_DEFAULT = "TRANSLATE_DEFAULT"
    TRANSLATE_DEFAULT_AND_ADDITIONAL = "TRANSLATE_DEFAULT_AND_ADDITIONAL"


@dataclass(frozen=True, slots=True)
class RegionSelectorEntry:
    number: int
    region: OcrRegion
    is_default: bool

    def __post_init__(self) -> None:
        if isinstance(self.number, bool) or not isinstance(self.number, int):
            raise TypeError("number must be an integer.")
        if not 1 <= self.number <= 9:
            raise ValueError("number must be between 1 and 9.")
        if not isinstance(self.region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if not isinstance(self.is_default, bool):
            raise TypeError("is_default must be a boolean.")


@dataclass(frozen=True, slots=True)
class RegionSelectorSnapshot:
    profile_id: str
    profile_updated_at: datetime
    entries: tuple[RegionSelectorEntry, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.profile_id, str) or not self.profile_id:
            raise ValueError("profile_id must be non-empty.")
        if not isinstance(self.profile_updated_at, datetime):
            raise TypeError("profile_updated_at must be a datetime.")
        if not isinstance(self.entries, tuple) or any(
            not isinstance(entry, RegionSelectorEntry) for entry in self.entries
        ):
            raise TypeError("entries must contain RegionSelectorEntry values.")
        numbers = tuple(entry.number for entry in self.entries)
        region_ids = tuple(entry.region.id for entry in self.entries)
        if len(numbers) != len(set(numbers)) or len(region_ids) != len(set(region_ids)):
            raise ValueError("selector entries must be unique.")
        if self.entries and not self.entries[0].is_default:
            raise ValueError("the default Region must be the first selector entry.")

    def select(self, number: int) -> OcrRegion | None:
        if isinstance(number, bool) or not isinstance(number, int):
            raise TypeError("number must be an integer.")
        return next(
            (entry.region for entry in self.entries if entry.number == number),
            None,
        )

    def is_current(self, profile: GameProfile | None) -> bool:
        return (
            profile is not None
            and profile.id == self.profile_id
            and profile.updated_at == self.profile_updated_at
        )


def build_region_selector_snapshot(profile: GameProfile) -> RegionSelectorSnapshot:
    if not isinstance(profile, GameProfile):
        raise TypeError("profile must be GameProfile.")
    enabled = (
        profile.default_region,
        *(
            region
            for region in profile.regions
            if region.id != profile.default_region_id and region.enabled
        ),
    )
    entries = tuple(
        RegionSelectorEntry(
            number=index,
            region=region,
            is_default=region.id == profile.default_region_id,
        )
        for index, region in enumerate(enabled[:9], start=1)
    )
    return RegionSelectorSnapshot(profile.id, profile.updated_at, entries)


@dataclass(frozen=True, slots=True)
class ShortcutHelpEntry:
    action: str
    label: str
    chord: str

    def __post_init__(self) -> None:
        for value, field_name in (
            (self.action, "action"),
            (self.label, "label"),
            (self.chord, "chord"),
        ):
            if not isinstance(value, str) or not value or value != value.strip():
                raise ValueError(f"{field_name} must be non-empty trimmed text.")


def build_shortcut_help_entries(
    registry: EffectiveHotkeyRegistry,
) -> tuple[ShortcutHelpEntry, ...]:
    """Project the active native registry into the single help presentation model."""

    if not isinstance(registry, EffectiveHotkeyRegistry):
        raise TypeError("registry must be EffectiveHotkeyRegistry.")
    return tuple(
        ShortcutHelpEntry(
            action=entry.invocation.action.value,
            label=entry.action_text,
            chord=entry.chord_text,
        )
        for entry in registry.entries
    )


__all__ = [
    "RegionSelectorAction",
    "RegionSelectorEntry",
    "RegionSelectorSnapshot",
    "ShortcutHelpEntry",
    "build_region_selector_snapshot",
    "build_shortcut_help_entries",
]
