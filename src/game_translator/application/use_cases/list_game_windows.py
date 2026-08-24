from game_translator.application.ports.window_catalog import WindowCatalog
from game_translator.domain.models import GameWindow


class ListGameWindows:
    def __init__(self, catalog: WindowCatalog) -> None:
        self._catalog = catalog

    def execute(self) -> tuple[GameWindow, ...]:
        return tuple(self._catalog.list_visible())

