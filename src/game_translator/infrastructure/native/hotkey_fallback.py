from __future__ import annotations

from game_translator.application.ports.hotkey import (
    HotkeyRegistration,
    HotkeyTriggerHandler,
)
from game_translator.domain.errors import CapabilityUnavailable


class UnavailableGlobalHotkeyRegistrar:
    def __init__(self, reason: str) -> None:
        self._reason = reason
        self._closed = False

    def start(self, handler: HotkeyTriggerHandler) -> None:
        if self._closed:
            raise RuntimeError("The hotkey registrar is closed.")
        if not callable(handler):
            raise TypeError("handler must be callable.")

    def replace_all(
        self,
        registrations: tuple[HotkeyRegistration, ...],
    ) -> None:
        if registrations:
            raise CapabilityUnavailable("global_hotkeys", self._reason)

    def clear(self) -> None:
        return

    def close(self) -> None:
        self._closed = True


__all__ = ["UnavailableGlobalHotkeyRegistrar"]
