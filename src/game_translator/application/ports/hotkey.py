from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from game_translator.domain.hotkey import HotkeyBinding, HotkeyChord, HotkeyInvocation

HotkeyTriggerHandler = Callable[[HotkeyInvocation], None]


@dataclass(frozen=True, slots=True)
class HotkeyRegistration:
    invocation: HotkeyInvocation
    chord: HotkeyChord


class HotkeyRegistrationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        registration: HotkeyRegistration | None = None,
        rollback_succeeded: bool = True,
    ) -> None:
        super().__init__(message)
        self.registration = registration
        self.rollback_succeeded = rollback_succeeded


class HotkeyRepository(Protocol):
    def list_for_scope(
        self,
        game_profile_id: str | None,
    ) -> tuple[HotkeyBinding, ...]: ...

    def replace_scope(
        self,
        game_profile_id: str | None,
        bindings: tuple[HotkeyBinding, ...],
    ) -> None: ...


class GlobalHotkeyRegistrar(Protocol):
    def start(self, handler: HotkeyTriggerHandler) -> None: ...

    def replace_all(
        self,
        registrations: tuple[HotkeyRegistration, ...],
    ) -> None: ...

    def clear(self) -> None: ...

    def close(self) -> None: ...


__all__ = [
    "GlobalHotkeyRegistrar",
    "HotkeyRegistration",
    "HotkeyRegistrationError",
    "HotkeyRepository",
    "HotkeyTriggerHandler",
]
