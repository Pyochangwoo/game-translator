from __future__ import annotations

from typing import Protocol

from game_translator.domain.profile import GameProfile


class ProfileRepository(Protocol):
    def list(self) -> tuple[GameProfile, ...]: ...

    def get(self, profile_id: str) -> GameProfile | None: ...

    def save(self, profile: GameProfile, *, make_active: bool = False) -> None: ...

    def delete(self, profile_id: str) -> bool:
        """Atomically delete the Profile aggregate and clear its active marker."""
        ...

    def get_active_profile_id(self) -> str | None: ...

    def set_active_profile_id(self, profile_id: str | None) -> None: ...


__all__ = ["ProfileRepository"]
