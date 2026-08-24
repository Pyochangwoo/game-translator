from dataclasses import replace
from datetime import UTC, datetime

from game_translator.application.hotkeys import (
    DEFAULT_GLOBAL_HOTKEY_BINDINGS,
    resolve_effective_hotkeys,
)
from game_translator.application.region_selector import (
    build_region_selector_snapshot,
    build_shortcut_help_entries,
)
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
DEFAULT_ID = "33333333-3333-4333-8333-333333333333"
CHOICE_ID = "44444444-4444-4444-8444-444444444444"
DISABLED_ID = "55555555-5555-4555-8555-555555555555"


def _region(
    region_id: str,
    name: str,
    *,
    enabled: bool = True,
    additional: bool = False,
) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.2, 0.6, 0.3),
        enabled=enabled,
        is_additional_target=additional,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game", "Game"),
        default_region_id=DEFAULT_ID,
        regions=(
            _region(CHOICE_ID, "Choice", additional=True),
            _region(DISABLED_ID, "Disabled", enabled=False),
            _region(DEFAULT_ID, "Dialogue"),
        ),
        created_at=now,
        updated_at=now,
    )


def test_selector_snapshots_default_first_then_enabled_profile_order() -> None:
    snapshot = build_region_selector_snapshot(_profile())

    assert [(entry.number, entry.region.id, entry.is_default) for entry in snapshot.entries] == [
        (1, DEFAULT_ID, True),
        (2, CHOICE_ID, False),
    ]
    assert snapshot.select(1).id == DEFAULT_ID  # type: ignore[union-attr]
    assert snapshot.select(9) is None


def test_selector_revision_check_rejects_profile_changes() -> None:
    profile = _profile()
    snapshot = build_region_selector_snapshot(profile)

    assert snapshot.is_current(profile)
    assert not snapshot.is_current(
        replace(profile, updated_at=datetime(2026, 8, 22, 0, 0, 1, tzinfo=UTC))
    )


def test_shortcut_help_projects_the_effective_registry_without_a_second_mapping() -> None:
    registry = resolve_effective_hotkeys(DEFAULT_GLOBAL_HOTKEY_BINDINGS, _profile())

    entries = build_shortcut_help_entries(registry)

    assert [(entry.action, entry.label, entry.chord) for entry in entries] == [
        (
            entry.invocation.action.value,
            entry.action_text,
            entry.chord_text,
        )
        for entry in registry.entries
    ]
