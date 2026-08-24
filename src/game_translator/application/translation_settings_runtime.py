from __future__ import annotations

from threading import RLock

from game_translator.domain.translation_settings import ProfileTranslationSettings


class ActiveTranslationSettings:
    """Atomically publish one completed Profile settings snapshot to workers."""

    def __init__(self, initial: ProfileTranslationSettings | None = None) -> None:
        if initial is not None and not isinstance(initial, ProfileTranslationSettings):
            raise TypeError("initial must be ProfileTranslationSettings or None.")
        self._lock = RLock()
        self._settings = initial

    def activate(self, settings: ProfileTranslationSettings | None) -> None:
        if settings is not None and not isinstance(settings, ProfileTranslationSettings):
            raise TypeError("settings must be ProfileTranslationSettings or None.")
        with self._lock:
            self._settings = settings

    def current(self) -> ProfileTranslationSettings:
        with self._lock:
            settings = self._settings
        if settings is None:
            raise ValueError("The active Profile has no translation settings.")
        return settings

    def for_profile(self, profile_id: str) -> ProfileTranslationSettings:
        if not isinstance(profile_id, str) or not profile_id.strip():
            raise ValueError("profile_id must be non-empty text.")
        settings = self.current()
        if settings.profile_id != profile_id:
            raise ValueError("The requested Profile settings are not active.")
        return settings


__all__ = ["ActiveTranslationSettings"]
