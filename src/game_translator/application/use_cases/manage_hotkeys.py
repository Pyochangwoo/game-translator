from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from threading import RLock

from game_translator.application.hotkeys import (
    EffectiveHotkeyRegistry,
    HotkeyConfiguration,
    resolve_effective_hotkeys,
    validate_hotkey_scope,
)
from game_translator.application.ports.hotkey import (
    GlobalHotkeyRegistrar,
    HotkeyRegistration,
    HotkeyRepository,
    HotkeyTriggerHandler,
)
from game_translator.domain.hotkey import HotkeyBinding
from game_translator.domain.profile import GameProfile


@dataclass(frozen=True, slots=True)
class HotkeyUpdateFailure(RuntimeError):
    persistence_error: Exception
    native_rollback_succeeded: bool

    def __str__(self) -> str:
        if self.native_rollback_succeeded:
            return "The hotkey settings were not saved; the previous registry was restored."
        return "The hotkey settings failed and all native hotkeys were disabled."


class ManageHotkeys:
    def __init__(
        self,
        repository: HotkeyRepository,
        registrar: GlobalHotkeyRegistrar,
    ) -> None:
        self._repository = repository
        self._registrar = registrar
        self._lock = RLock()
        self._profile: GameProfile | None = None
        self._configuration = HotkeyConfiguration(
            global_bindings=(),
            profile_bindings=(),
            effective=EffectiveHotkeyRegistry(profile_id=None, entries=()),
        )
        self._started = False
        self._closed = False

    @property
    def configuration(self) -> HotkeyConfiguration:
        with self._lock:
            return self._configuration

    def start(
        self,
        profile: GameProfile | None,
        handler: HotkeyTriggerHandler,
    ) -> HotkeyConfiguration:
        with self._lock:
            if self._closed:
                raise RuntimeError("The hotkey manager is closed.")
            if self._started:
                raise RuntimeError("The hotkey manager is already started.")
            self._registrar.start(handler)
            self._started = True
            return self._activate_unlocked(profile)

    def activate(self, profile: GameProfile | None) -> HotkeyConfiguration:
        with self._lock:
            return self._activate_unlocked(profile)

    def _activate_unlocked(
        self,
        profile: GameProfile | None,
    ) -> HotkeyConfiguration:
        if not self._started:
            raise RuntimeError("The hotkey manager is not started.")
        if profile is not None and not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile or None.")
        global_bindings = self._repository.list_for_scope(None)
        profile_bindings = (
            () if profile is None else self._repository.list_for_scope(profile.id)
        )
        effective = resolve_effective_hotkeys(
            global_bindings,
            profile,
            profile_bindings,
        )
        self._registrar.replace_all(_native_registrations(effective))
        self._profile = profile
        self._configuration = HotkeyConfiguration(
            global_bindings=global_bindings,
            profile_bindings=profile_bindings,
            effective=effective,
        )
        return self._configuration

    def replace_scope(
        self,
        game_profile_id: str | None,
        bindings: tuple[HotkeyBinding, ...],
    ) -> HotkeyConfiguration:
        with self._lock:
            return self._replace_scope_unlocked(game_profile_id, bindings)

    def _replace_scope_unlocked(
        self,
        game_profile_id: str | None,
        bindings: tuple[HotkeyBinding, ...],
    ) -> HotkeyConfiguration:
        if not self._started:
            raise RuntimeError("The hotkey manager is not started.")
        validate_hotkey_scope(game_profile_id, bindings)
        if game_profile_id is not None and (
            self._profile is None or self._profile.id != game_profile_id
        ):
            raise ValueError("Only the active Profile hotkey scope can be edited.")

        previous = self._configuration
        global_bindings = (
            bindings if game_profile_id is None else previous.global_bindings
        )
        profile_bindings = (
            bindings if game_profile_id is not None else previous.profile_bindings
        )
        effective = resolve_effective_hotkeys(
            global_bindings,
            self._profile,
            profile_bindings,
        )
        self._registrar.replace_all(_native_registrations(effective))
        try:
            self._repository.replace_scope(game_profile_id, bindings)
        except Exception as persistence_error:
            native_rollback_succeeded = True
            try:
                self._registrar.replace_all(
                    _native_registrations(previous.effective)
                )
            except Exception:
                native_rollback_succeeded = False
                with suppress(Exception):
                    self._registrar.clear()
            raise HotkeyUpdateFailure(
                persistence_error=persistence_error,
                native_rollback_succeeded=native_rollback_succeeded,
            ) from persistence_error

        self._configuration = HotkeyConfiguration(
            global_bindings=global_bindings,
            profile_bindings=profile_bindings,
            effective=effective,
        )
        return self._configuration

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._registrar.close()


def _native_registrations(
    registry: EffectiveHotkeyRegistry,
) -> tuple[HotkeyRegistration, ...]:
    return tuple(
        HotkeyRegistration(entry.invocation, entry.binding.chord)
        for entry in registry.entries
    )


__all__ = ["HotkeyUpdateFailure", "ManageHotkeys"]
