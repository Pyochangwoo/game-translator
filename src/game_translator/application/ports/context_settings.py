from __future__ import annotations

from typing import Protocol

from game_translator.domain.context import ContextSettings


class ContextSettingsRepository(Protocol):
    """Persist one context-policy snapshot per game Profile."""

    def load(self, game_profile_id: str) -> ContextSettings:
        """Return the saved snapshot or the domain defaults when none exists."""
        ...

    def save(self, game_profile_id: str, settings: ContextSettings) -> None:
        """Atomically replace every persisted setting for one Profile."""
        ...

    def delete(self, game_profile_id: str) -> bool:
        """Delete only the Profile's settings and report whether a row existed."""
        ...


__all__ = ["ContextSettingsRepository"]
