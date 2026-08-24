from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from game_translator.application.hotkeys import DEFAULT_GLOBAL_HOTKEY_BINDINGS
from game_translator.application.use_cases.manage_overlay import ManageOverlaySettings
from game_translator.domain import (
    GameProfile,
    HotkeyAction,
    HotkeyBinding,
    HotkeyChord,
    NormalizedRect,
    OcrRecognitionOptions,
    OcrRegion,
    RegionType,
)
from game_translator.domain.overlay import OverlayMode
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyHotkeyRepository,
    SqlAlchemyOverlaySettingsRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    downgrade_database,
    initialize_database,
)
from game_translator.infrastructure.persistence.models import HotkeyBindingRecord

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEFAULT_ID = "22222222-2222-4222-8222-222222222222"
CHOICE_ID = "33333333-3333-4333-8333-333333333333"


def _profile(*, choice_enabled: bool = True) -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    default = OcrRegion(
        id=DEFAULT_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 0.5),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    choice = replace(
        default,
        id=CHOICE_ID,
        name="Choice",
        region_type=RegionType.CHOICE,
        rect=NormalizedRect(0, 0.5, 1, 0.5),
        enabled=choice_enabled,
        is_additional_target=choice_enabled,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id="44444444-4444-4444-8444-444444444444",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Class", r"\AGame\Z"),
        default_region_id=DEFAULT_ID,
        regions=(default, choice),
        created_at=now,
        updated_at=now,
    )


def _binding(
    binding_id: str,
    action: HotkeyAction,
    key: str,
    *,
    profile_id: str | None = None,
    region_id: str | None = None,
    enabled: bool = True,
) -> HotkeyBinding:
    return HotkeyBinding(
        id=binding_id,
        game_profile_id=profile_id,
        region_id=region_id,
        action=action,
        chord=HotkeyChord(key, ctrl=True),
        enabled=enabled,
    )


def test_hotkey_repository_round_trips_global_profile_mask_and_direct_region(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "hotkeys.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    repository = SqlAlchemyHotkeyRepository(engine)
    global_binding = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
    )
    disabled_mask = _binding(
        "66666666-6666-4666-8666-666666666666",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
        profile_id=PROFILE_ID,
        enabled=False,
    )
    direct = _binding(
        "77777777-7777-4777-8777-777777777777",
        HotkeyAction.TRANSLATE_REGION,
        "R",
        profile_id=PROFILE_ID,
        region_id=CHOICE_ID,
    )

    repository.replace_scope(None, (global_binding,))
    repository.replace_scope(PROFILE_ID, (disabled_mask, direct))

    assert repository.list_for_scope(None) == (global_binding,)
    assert repository.list_for_scope(PROFILE_ID) == (disabled_mask, direct)

    assert SqlAlchemyProfileRepository(engine).delete(PROFILE_ID) is True
    with engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(HotkeyBindingRecord)
        ) == 1
    engine.dispose()


def test_phase8_migration_seeds_safe_global_bindings_once(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "hotkeys.db")
    initialize_database(engine)
    repository = SqlAlchemyHotkeyRepository(engine)

    assert repository.list_for_scope(None) == DEFAULT_GLOBAL_HOTKEY_BINDINGS
    assert tuple(
        binding.chord.display_text for binding in DEFAULT_GLOBAL_HOTKEY_BINDINGS
    ) == (
        "Ctrl+Shift+T",
        "Ctrl+Shift+A",
        "Ctrl+Shift+E",
        "Ctrl+Shift+R",
        "Ctrl+Shift+C",
        "Ctrl+Shift+O",
        "Ctrl+Shift+I",
        "Ctrl+Alt+Shift+M",
        "Ctrl+Shift+H",
    )

    repository.replace_scope(None, ())
    initialize_database(engine)
    assert repository.list_for_scope(None) == ()
    engine.dispose()


def test_direct_region_validation_rolls_back_previous_scope(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "hotkeys.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile(choice_enabled=False))
    repository = SqlAlchemyHotkeyRepository(engine)
    previous = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
        profile_id=PROFILE_ID,
    )
    repository.replace_scope(PROFILE_ID, (previous,))
    invalid = _binding(
        "66666666-6666-4666-8666-666666666666",
        HotkeyAction.TRANSLATE_REGION,
        "R",
        profile_id=PROFILE_ID,
        region_id=CHOICE_ID,
    )

    with pytest.raises(ValueError, match="enabled Region"):
        repository.replace_scope(PROFILE_ID, (invalid,))

    assert repository.list_for_scope(PROFILE_ID) == (previous,)
    engine.dispose()


def test_global_partial_unique_index_rejects_duplicate_action(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "hotkeys.db")
    initialize_database(engine)
    repository = SqlAlchemyHotkeyRepository(engine)
    first = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.SHOW_SHORTCUT_HELP,
        "H",
    )
    repository.replace_scope(None, (first,))

    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            HotkeyBindingRecord.__table__.insert().values(
                id="66666666-6666-4666-8666-666666666666",
                game_profile_id=None,
                region_id=None,
                action=HotkeyAction.SHOW_SHORTCUT_HELP.value,
                key="J",
                ctrl=True,
                alt=False,
                shift=False,
                win=False,
                enabled=True,
            )
        )
    engine.dispose()


def test_hotkey_migration_downgrades_and_reupgrades_from_phase7(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "hotkeys.db")
    initialize_database(engine)
    assert inspect(engine).has_table("hotkey_bindings")

    downgrade_database(engine, "0003_phase7_ocr_column_contract")
    assert not inspect(engine).has_table("hotkey_bindings")

    initialize_database(engine)
    assert inspect(engine).has_table("hotkey_bindings")
    engine.dispose()


def test_overlay_edit_hotkey_migration_preserves_existing_bindings_and_downgrades(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "overlay-edit-hotkey.db")
    initialize_database(engine)
    downgrade_database(engine, "0012_phase18_ai_provider_ownership")
    repository = SqlAlchemyHotkeyRepository(engine)
    existing = HotkeyBinding(
        id="55555555-5555-4555-8555-555555555555",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.SHOW_SHORTCUT_HELP,
        chord=HotkeyChord("M", ctrl=True, alt=True, shift=True),
    )
    repository.replace_scope(None, (existing,))

    initialize_database(engine)

    upgraded = repository.list_for_scope(None)
    assert existing in upgraded
    seeded = next(
        binding
        for binding in upgraded
        if binding.action is HotkeyAction.TOGGLE_OVERLAY_EDITING
    )
    assert seeded.chord == HotkeyChord("M", ctrl=True, alt=True, shift=True)
    assert seeded.enabled is False

    downgrade_database(engine, "0012_phase18_ai_provider_ownership")

    assert repository.list_for_scope(None) == (existing,)
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            HotkeyBindingRecord.__table__.insert().values(
                id="66666666-6666-4666-8666-666666666666",
                game_profile_id=None,
                region_id=None,
                action=HotkeyAction.TOGGLE_OVERLAY_EDITING.value,
                key="M",
                ctrl=True,
                alt=True,
                shift=True,
                win=False,
                enabled=True,
            )
        )

    initialize_database(engine)
    assert existing in repository.list_for_scope(None)
    engine.dispose()


def test_overlay_edit_hotkey_migration_repairs_durable_editing_geometry(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "overlay-edit-state.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    overlays = SqlAlchemyOverlaySettingsRepository(engine)
    settings = ManageOverlaySettings(
        overlays,
        id_factory=lambda: "88888888-8888-4888-8888-888888888888",
    ).get_or_create(PROFILE_ID)
    downgrade_database(engine, "0012_phase18_ai_provider_ownership")
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE overlay_settings SET activation_mode = 'EDITING', "
                "x = 0.2, y = 0.1, width = 0.6, height = 0.4, locked = 0 "
                "WHERE id = :settings_id"
            ),
            {"settings_id": settings.id},
        )

    initialize_database(engine)

    repaired = overlays.get(PROFILE_ID)
    assert repaired is not None
    assert repaired.mode is OverlayMode.VISIBLE
    assert repaired.locked is True
    assert repaired.rect == NormalizedRect(0.2, 0.1, 0.6, 0.4)

    downgrade_database(engine, "0012_phase18_ai_provider_ownership")
    assert overlays.get(PROFILE_ID) == repaired
    engine.dispose()


def test_overlay_edit_hotkey_migration_avoids_reserved_binding_id_collision(
    tmp_path,
) -> None:
    reserved_id = "10000000-0000-4000-8000-000000000009"
    engine = create_sqlite_engine(tmp_path / "overlay-edit-id-collision.db")
    initialize_database(engine)
    downgrade_database(engine, "0012_phase18_ai_provider_ownership")
    with engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE hotkey_bindings SET id = :reserved_id "
                "WHERE id = '10000000-0000-4000-8000-000000000001'"
            ),
            {"reserved_id": reserved_id},
        )

    initialize_database(engine)

    bindings = SqlAlchemyHotkeyRepository(engine).list_for_scope(None)
    occupied = next(
        binding
        for binding in bindings
        if binding.action is HotkeyAction.TRANSLATE_DEFAULT
    )
    seeded = next(
        binding
        for binding in bindings
        if binding.action is HotkeyAction.TOGGLE_OVERLAY_EDITING
    )
    assert occupied.id == reserved_id
    assert seeded.id != reserved_id
    assert seeded.enabled is True

    downgrade_database(engine, "0012_phase18_ai_provider_ownership")
    remaining = SqlAlchemyHotkeyRepository(engine).list_for_scope(None)
    assert occupied in remaining
    assert all(
        binding.action is not HotkeyAction.TOGGLE_OVERLAY_EDITING
        for binding in remaining
    )
    engine.dispose()
