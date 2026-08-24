from __future__ import annotations

import sys

import pytest

from game_translator.application.ports import HotkeyRegistration
from game_translator.domain import HotkeyAction, HotkeyChord, HotkeyInvocation
from game_translator.infrastructure.native.windows import (
    WindowsGlobalHotkeyRegistrar,
)


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows RegisterHotKey")
def test_windows_hotkey_message_pump_registers_replaces_and_closes() -> None:
    registrar = WindowsGlobalHotkeyRegistrar(command_timeout_seconds=2)
    registrar.start(lambda _invocation: None)
    try:
        registrar.replace_all(
            (
                HotkeyRegistration(
                    HotkeyInvocation(HotkeyAction.SHOW_SHORTCUT_HELP),
                    HotkeyChord("F23", ctrl=True, shift=True),
                ),
            )
        )
        registrar.clear()
    finally:
        registrar.close()
        registrar.close()
