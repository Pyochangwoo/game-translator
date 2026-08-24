from typing import Protocol

from game_translator.domain.models import CapturedFrame, GameWindow


class CaptureProvider(Protocol):
    """Capture the complete visible client area of a selected game window."""

    def capture_client(self, window: GameWindow) -> CapturedFrame: ...
