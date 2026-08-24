from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from uuid import uuid4

from game_translator.application.ports.overlay import OverlaySettingsRepository
from game_translator.domain.models import NormalizedRect
from game_translator.domain.overlay import OverlayMode, OverlaySettings, OverlayType

DEFAULT_TRANSLATION_OVERLAY_RECT = NormalizedRect(
    x=0.1,
    y=0.6,
    width=0.8,
    height=0.3,
)


class ManageOverlaySettings:
    def __init__(
        self,
        repository: OverlaySettingsRepository,
        *,
        id_factory: Callable[[], object] = uuid4,
    ) -> None:
        if not callable(id_factory):
            raise TypeError("id_factory must be callable.")
        self._repository = repository
        self._id_factory = id_factory

    def get_or_create(
        self,
        profile_id: str,
        overlay_type: OverlayType = OverlayType.TRANSLATION,
    ) -> OverlaySettings:
        stored = self._repository.get(profile_id, overlay_type)
        if stored is not None:
            return stored
        settings = OverlaySettings(
            id=str(self._id_factory()),
            profile_id=profile_id,
            overlay_type=overlay_type,
            mode=OverlayMode.VISIBLE,
            rect=DEFAULT_TRANSLATION_OVERLAY_RECT,
            opacity=0.92,
            locked=True,
        )
        self._repository.save(settings)
        return settings

    def save(self, settings: OverlaySettings) -> OverlaySettings:
        if not isinstance(settings, OverlaySettings):
            raise TypeError("settings must be OverlaySettings.")
        persisted = (
            replace(settings, mode=OverlayMode.VISIBLE, locked=True)
            if settings.mode is OverlayMode.EDITING
            else settings
        )
        self._repository.save(persisted)
        return persisted


__all__ = ["DEFAULT_TRANSLATION_OVERLAY_RECT", "ManageOverlaySettings"]
