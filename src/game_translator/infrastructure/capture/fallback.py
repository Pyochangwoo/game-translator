from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.models import CapturedFrame, GameWindow


class UnavailableCaptureProvider:
    """Capture port used when the current platform has no native implementation."""

    def __init__(self, reason: str) -> None:
        self._reason = reason

    def capture_client(self, window: GameWindow) -> CapturedFrame:
        del window
        raise CapabilityUnavailable("capture", self._reason)
