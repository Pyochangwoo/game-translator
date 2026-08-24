from __future__ import annotations

from typing import Protocol

from game_translator.domain.overlay import OverlaySettings, OverlayType


class OverlaySettingsRepository(Protocol):
    def get(
        self,
        profile_id: str,
        overlay_type: OverlayType = OverlayType.TRANSLATION,
    ) -> OverlaySettings | None: ...

    def save(self, settings: OverlaySettings) -> None: ...


__all__ = ["OverlaySettingsRepository"]
