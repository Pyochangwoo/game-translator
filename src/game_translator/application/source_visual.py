from __future__ import annotations

import math
from dataclasses import dataclass, field

from game_translator.domain.models import CapturedFrame, PixelRect
from game_translator.domain.ocr import OcrBounds


@dataclass(frozen=True, slots=True)
class SourceVisualSnapshot:
    """In-memory, source-text-removed Region image for an in-place surface."""

    background: CapturedFrame = field(repr=False)
    pixel_rect: PixelRect
    content_bounds: OcrBounds
    cleanup_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.background, CapturedFrame):
            raise TypeError("background must be CapturedFrame.")
        if not isinstance(self.pixel_rect, PixelRect):
            raise TypeError("pixel_rect must be PixelRect.")
        if (
            self.pixel_rect.width != self.background.width
            or self.pixel_rect.height != self.background.height
        ):
            raise ValueError("pixel_rect size must match the background frame.")
        if not isinstance(self.content_bounds, OcrBounds):
            raise TypeError("content_bounds must be OcrBounds.")
        if (
            self.content_bounds.right > self.background.width
            or self.content_bounds.bottom > self.background.height
        ):
            raise ValueError("content_bounds must fit inside the background frame.")
        if isinstance(self.cleanup_ms, bool) or not isinstance(
            self.cleanup_ms,
            (int, float),
        ):
            raise TypeError("cleanup_ms must be a number.")
        cleanup_ms = float(self.cleanup_ms)
        if not math.isfinite(cleanup_ms) or cleanup_ms < 0:
            raise ValueError("cleanup_ms must be finite and non-negative.")
        object.__setattr__(self, "cleanup_ms", cleanup_ms)


__all__ = ["SourceVisualSnapshot"]
