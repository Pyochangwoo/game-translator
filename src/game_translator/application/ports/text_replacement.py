from __future__ import annotations

from typing import Protocol

from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.domain.models import CapturedFrame, PixelRect
from game_translator.domain.ocr import OcrLine


class TextReplacementCleaner(Protocol):
    def clean(
        self,
        frame: CapturedFrame,
        pixel_rect: PixelRect,
        lines: tuple[OcrLine, ...],
        *,
        coordinate_scale: float,
    ) -> SourceVisualSnapshot | None: ...


__all__ = ["TextReplacementCleaner"]
