from collections.abc import Sequence
from typing import Protocol

from game_translator.domain.models import GameWindow


class WindowCatalog(Protocol):
    def list_visible(self) -> Sequence[GameWindow]: ...

