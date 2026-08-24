from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from game_translator.domain.models import NormalizedRect


class OverlayMode(StrEnum):
    HIDDEN = "HIDDEN"
    VISIBLE = "VISIBLE"
    INTERACTIVE = "INTERACTIVE"
    EDITING = "EDITING"
    DISABLED = "DISABLED"


class OverlayType(StrEnum):
    TRANSLATION = "TRANSLATION"


def _canonical_uuid(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError(f"{field_name} must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError(f"{field_name} must be a non-nil canonical UUID.")
    return value


@dataclass(frozen=True, slots=True)
class OverlaySettings:
    id: str
    profile_id: str
    mode: OverlayMode
    rect: NormalizedRect
    opacity: float = 0.92
    locked: bool = True
    overlay_type: OverlayType = OverlayType.TRANSLATION

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        _canonical_uuid(self.profile_id, "profile_id")
        if not isinstance(self.mode, OverlayMode):
            raise TypeError("mode must be OverlayMode.")
        if not isinstance(self.rect, NormalizedRect):
            raise TypeError("rect must be NormalizedRect.")
        if isinstance(self.opacity, bool) or not isinstance(
            self.opacity,
            (int, float),
        ):
            raise TypeError("opacity must be a number.")
        opacity = float(self.opacity)
        if not math.isfinite(opacity) or not 0.1 <= opacity <= 1.0:
            raise ValueError("opacity must be between 0.1 and 1.0.")
        if not isinstance(self.locked, bool):
            raise TypeError("locked must be a boolean.")
        if not isinstance(self.overlay_type, OverlayType):
            raise TypeError("overlay_type must be OverlayType.")
        object.__setattr__(self, "opacity", opacity)

    @property
    def enabled(self) -> bool:
        return self.mode is not OverlayMode.DISABLED

    @property
    def click_through(self) -> bool:
        return self.mode in (
            OverlayMode.HIDDEN,
            OverlayMode.VISIBLE,
            OverlayMode.DISABLED,
        )


@dataclass(frozen=True, slots=True)
class ScreenRect:
    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        values = (self.x, self.y, self.width, self.height)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
            raise TypeError("screen rectangle values must be integers.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("screen rectangle size must be positive.")


__all__ = ["OverlayMode", "OverlaySettings", "OverlayType", "ScreenRect"]
