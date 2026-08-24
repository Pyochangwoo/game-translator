from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from game_translator.application.hotkeys import (
    DEFAULT_GLOBAL_HOTKEY_BINDINGS,
    HotkeyChordConflictError,
    HotkeyRegistryError,
    resolve_effective_hotkeys,
)
from game_translator.application.ports import HotkeyRegistration
from game_translator.application.use_cases import HotkeyUpdateFailure, ManageHotkeys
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
from game_translator.domain.window_matcher import WindowMatcher

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEFAULT_ID = "22222222-2222-4222-8222-222222222222"
CHOICE_ID = "33333333-3333-4333-8333-333333333333"


def _region(region_id: str, name: str, *, enabled: bool = True) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 1),
        enabled=enabled,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _profile(*, choice_enabled: bool = True) -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id="44444444-4444-4444-8444-444444444444",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Class", r"\AGame\Z"),
        default_region_id=DEFAULT_ID,
        regions=(
            _region(DEFAULT_ID, "Dialogue"),
            replace(
                _region(CHOICE_ID, "Choice", enabled=choice_enabled),
                region_type=RegionType.CHOICE,
                is_additional_target=choice_enabled,
            ),
        ),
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


def test_profile_disabled_override_masks_global_and_direct_region_is_displayed() -> None:
    global_default = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
    )
    disabled_override = _binding(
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
    global_registry = resolve_effective_hotkeys((global_default,), _profile(), ())

    registry = resolve_effective_hotkeys(
        (global_default,),
        _profile(),
        (disabled_override, direct),
    )

    assert tuple(entry.invocation.action for entry in registry.entries) == (
        HotkeyAction.TRANSLATE_REGION,
    )
    assert global_registry.entries[0].scope_text == "전체 창"
    assert registry.entries[0].scope_text == "현재 창 Profile"
    assert registry.help_lines == ("Choice 영역 번역: Ctrl+R",)


def test_default_registry_exposes_live_overlay_geometry_editing() -> None:
    registry = resolve_effective_hotkeys(DEFAULT_GLOBAL_HOTKEY_BINDINGS)

    editing = next(
        entry
        for entry in registry.entries
        if entry.invocation.action is HotkeyAction.TOGGLE_OVERLAY_EDITING
    )
    assert editing.help_text == (
        "번역 화면 위치·크기 조절: Ctrl+Alt+Shift+M"
    )


def test_resolver_rejects_effective_chord_collision_and_disabled_region_target() -> None:
    global_default = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
    )
    profile_help = _binding(
        "66666666-6666-4666-8666-666666666666",
        HotkeyAction.SHOW_SHORTCUT_HELP,
        "D",
        profile_id=PROFILE_ID,
    )

    with pytest.raises(HotkeyChordConflictError):
        resolve_effective_hotkeys((global_default,), _profile(), (profile_help,))

    stale_direct = _binding(
        "77777777-7777-4777-8777-777777777777",
        HotkeyAction.TRANSLATE_REGION,
        "R",
        profile_id=PROFILE_ID,
        region_id=CHOICE_ID,
    )
    with pytest.raises(HotkeyRegistryError, match="enabled Region"):
        resolve_effective_hotkeys((), _profile(choice_enabled=False), (stale_direct,))


class FakeRepository:
    def __init__(self) -> None:
        self.scopes: dict[str | None, tuple[HotkeyBinding, ...]] = {}
        self.fail_replace = False

    def list_for_scope(self, profile_id: str | None) -> tuple[HotkeyBinding, ...]:
        return self.scopes.get(profile_id, ())

    def replace_scope(
        self,
        profile_id: str | None,
        bindings: tuple[HotkeyBinding, ...],
    ) -> None:
        if self.fail_replace:
            raise OSError("injected database failure")
        self.scopes[profile_id] = bindings


class FakeRegistrar:
    def __init__(self) -> None:
        self.current: tuple[HotkeyRegistration, ...] = ()
        self.handler = None
        self.fail_on: set[int] = set()
        self.replace_calls = 0
        self.clear_calls = 0
        self.closed = False

    def start(self, handler) -> None:
        self.handler = handler

    def replace_all(self, registrations: tuple[HotkeyRegistration, ...]) -> None:
        self.replace_calls += 1
        if self.replace_calls in self.fail_on:
            raise RuntimeError("injected native failure")
        self.current = registrations

    def clear(self) -> None:
        self.clear_calls += 1
        self.current = ()

    def close(self) -> None:
        self.closed = True


def test_manager_applies_native_before_persistence_and_restores_native_on_db_failure() -> None:
    repository = FakeRepository()
    registrar = FakeRegistrar()
    manager = ManageHotkeys(repository, registrar)
    manager.start(_profile(), lambda _invocation: None)
    old = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
    )
    manager.replace_scope(None, (old,))
    repository.fail_replace = True
    replacement = replace(old, chord=HotkeyChord("T", ctrl=True))

    with pytest.raises(HotkeyUpdateFailure) as captured:
        manager.replace_scope(None, (replacement,))

    assert captured.value.native_rollback_succeeded is True
    assert registrar.current[0].chord == old.chord
    assert repository.scopes[None] == (old,)


def test_manager_clears_native_registry_when_database_and_native_rollback_fail() -> None:
    repository = FakeRepository()
    registrar = FakeRegistrar()
    manager = ManageHotkeys(repository, registrar)
    manager.start(None, lambda _invocation: None)
    old = _binding(
        "55555555-5555-4555-8555-555555555555",
        HotkeyAction.TRANSLATE_DEFAULT,
        "D",
    )
    manager.replace_scope(None, (old,))
    repository.fail_replace = True
    registrar.fail_on.add(registrar.replace_calls + 2)
    replacement = replace(old, chord=HotkeyChord("T", ctrl=True))

    with pytest.raises(HotkeyUpdateFailure) as captured:
        manager.replace_scope(None, (replacement,))

    assert captured.value.native_rollback_succeeded is False
    assert registrar.current == ()
    assert registrar.clear_calls == 1


def test_manager_close_waits_for_an_in_flight_profile_activation() -> None:
    activation_entered = threading.Event()
    release_activation = threading.Event()

    class BlockingRepository(FakeRepository):
        def list_for_scope(
            self,
            profile_id: str | None,
        ) -> tuple[HotkeyBinding, ...]:
            if profile_id == PROFILE_ID:
                activation_entered.set()
                release_activation.wait(timeout=2)
            return super().list_for_scope(profile_id)

    registrar = FakeRegistrar()
    manager = ManageHotkeys(BlockingRepository(), registrar)
    manager.start(None, lambda _invocation: None)
    activation_errors: list[BaseException] = []
    close_finished = threading.Event()

    def activate() -> None:
        try:
            manager.activate(_profile())
        except BaseException as error:
            activation_errors.append(error)

    activation_thread = threading.Thread(target=activate)
    activation_thread.start()
    assert activation_entered.wait(timeout=1)

    close_thread = threading.Thread(
        target=lambda: (manager.close(), close_finished.set())
    )
    close_thread.start()
    assert not close_finished.wait(timeout=0.05)
    assert not registrar.closed

    release_activation.set()
    activation_thread.join(timeout=1)
    close_thread.join(timeout=1)

    assert not activation_thread.is_alive()
    assert not close_thread.is_alive()
    assert activation_errors == []
    assert registrar.closed
