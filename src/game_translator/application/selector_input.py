from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Protocol


class RegionSelectorInput(StrEnum):
    NUMBER_1 = "1"
    NUMBER_2 = "2"
    NUMBER_3 = "3"
    NUMBER_4 = "4"
    NUMBER_5 = "5"
    NUMBER_6 = "6"
    NUMBER_7 = "7"
    NUMBER_8 = "8"
    NUMBER_9 = "9"
    SHIFT = "SHIFT"
    CONTROL = "CONTROL"
    ESCAPE = "ESCAPE"

    @property
    def number(self) -> int | None:
        return int(self.value) if self.value.isdigit() else None


RegionSelectorInputHandler = Callable[[RegionSelectorInput], None]


class RegionSelectorInputSource(Protocol):
    """One-shot no-focus input source owned by the application runtime."""

    def start(self) -> None: ...

    def activate(self, handler: RegionSelectorInputHandler) -> None: ...

    def deactivate(self) -> None: ...

    def close(self) -> None: ...


__all__ = [
    "RegionSelectorInput",
    "RegionSelectorInputHandler",
    "RegionSelectorInputSource",
]
