from __future__ import annotations

from queue import Queue
from threading import Event
from time import monotonic, sleep

import pytest

from game_translator.application.ports import (
    HotkeyRegistration,
    HotkeyRegistrationError,
)
from game_translator.domain import HotkeyAction, HotkeyChord, HotkeyInvocation
from game_translator.infrastructure.native.windows.hotkeys import (
    _MOD_CONTROL,
    _MOD_NOREPEAT,
    _WM_APP_COMMAND,
    WindowsGlobalHotkeyRegistrar,
    _native_modifiers,
    _RegisteredHotkey,
    _replace_registration_set,
    _virtual_key,
)


def _registered(native_id: int, key: str) -> _RegisteredHotkey:
    return _RegisteredHotkey(
        native_id,
        HotkeyRegistration(
            HotkeyInvocation(HotkeyAction.TRANSLATE_DEFAULT),
            HotkeyChord(key, ctrl=True),
        ),
    )


class FakeApi:
    def __init__(self) -> None:
        self.registered: dict[int, HotkeyChord] = {}
        self.fail_key: str | None = None
        self.fail_rollback_key: str | None = None
        self.failed_once = False

    def register(self, native_id: int, chord: HotkeyChord) -> None:
        if chord.key == self.fail_key and not self.failed_once:
            self.failed_once = True
            raise OSError("injected registration failure")
        if chord.key == self.fail_rollback_key and self.failed_once:
            raise OSError("injected rollback failure")
        self.registered[native_id] = chord

    def unregister(self, native_id: int) -> None:
        self.registered.pop(native_id, None)


class BlockingMessageApi(FakeApi):
    def __init__(self) -> None:
        super().__init__()
        self.messages: Queue[tuple[int, int, int]] = Queue()
        self.register_started = Event()
        self.release_register = Event()

    def initialize_message_queue(self) -> int:
        return 1

    def post_command(self, thread_id: int) -> None:
        assert thread_id == 1
        self.messages.put((1, _WM_APP_COMMAND, 0))

    def get_message(self) -> tuple[int, int, int]:
        return self.messages.get(timeout=1)

    def register(self, native_id: int, chord: HotkeyChord) -> None:
        self.register_started.set()
        assert self.release_register.wait(timeout=1)
        super().register(native_id, chord)


def test_symbolic_keys_map_to_windows_vk_and_disable_repeat() -> None:
    assert _virtual_key("A") == 0x41
    assert _virtual_key("F11") == 0x7A
    assert _virtual_key("PAGE_UP") == 0x21
    assert _native_modifiers(HotkeyChord("A", ctrl=True)) == (
        _MOD_CONTROL | _MOD_NOREPEAT
    )


def test_native_registry_replacement_restores_previous_set_on_one_failure() -> None:
    api = FakeApi()
    previous = (_registered(1, "D"),)
    api.register(1, previous[0].registration.chord)
    desired = (_registered(1, "T"), _registered(2, "R"))
    api.fail_key = "R"

    with pytest.raises(HotkeyRegistrationError) as captured:
        _replace_registration_set(api, previous, desired)

    assert captured.value.rollback_succeeded is True
    assert api.registered == {1: previous[0].registration.chord}


def test_native_registry_fails_closed_when_rollback_is_rejected() -> None:
    api = FakeApi()
    previous = (_registered(1, "D"),)
    api.register(1, previous[0].registration.chord)
    desired = (_registered(1, "R"),)
    api.fail_key = "R"
    api.fail_rollback_key = "D"

    with pytest.raises(HotkeyRegistrationError) as captured:
        _replace_registration_set(api, previous, desired)

    assert captured.value.rollback_succeeded is False
    assert api.registered == {}


def test_timed_out_in_flight_registration_is_reverted_fail_closed() -> None:
    api = BlockingMessageApi()
    registrar = WindowsGlobalHotkeyRegistrar(
        command_timeout_seconds=0.05,
        api_factory=lambda: api,  # type: ignore[arg-type]
    )
    registrar.start(lambda _invocation: None)
    registration = _registered(1, "T").registration

    with pytest.raises(HotkeyRegistrationError, match="did not complete in time"):
        registrar.replace_all((registration,))

    assert api.register_started.is_set()
    api.release_register.set()
    deadline = monotonic() + 1
    while api.registered and monotonic() < deadline:
        sleep(0.01)

    assert api.registered == {}
    registrar.close()
