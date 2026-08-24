from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.models import GameWindow


class UnavailableWindowCatalog:
    def __init__(self, reason: str) -> None:
        self._reason = reason

    def list_visible(self) -> tuple[GameWindow, ...]:
        raise CapabilityUnavailable("window_detection", self._reason)

