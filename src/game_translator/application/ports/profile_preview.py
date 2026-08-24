from datetime import datetime
from pathlib import Path
from typing import Protocol

from game_translator.domain.models import CapturedFrame


class ProfilePreviewStore(Protocol):
    """Persist the last full-client example image for a saved Profile."""

    def save(
        self,
        profile_id: str,
        profile_updated_at: datetime,
        frame: CapturedFrame,
    ) -> Path: ...

    def locate(
        self,
        profile_id: str,
        profile_updated_at: datetime,
    ) -> Path | None:
        """Return the matching revision's PNG path, or ``None``."""
        ...

    def delete(self, profile_id: str) -> bool: ...


__all__ = ["ProfilePreviewStore"]
