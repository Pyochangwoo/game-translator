from __future__ import annotations

from threading import Lock
from time import perf_counter_ns

import cv2
import numpy as np

from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.domain.models import CapturedFrame, PixelFormat, PixelRect
from game_translator.domain.ocr import OcrBounds, OcrLine

_MIN_MASK_DENSITY = 0.002
_MAX_MASK_DENSITY = 0.60
_MAX_REPLACEMENT_PIXELS = 2_000_000


class OpenCvTextReplacementCleaner:
    """Remove high-contrast glyph candidates inside accepted OCR line bounds."""

    def clean(
        self,
        frame: CapturedFrame,
        pixel_rect: PixelRect,
        lines: tuple[OcrLine, ...],
        *,
        coordinate_scale: float,
    ) -> SourceVisualSnapshot | None:
        if not isinstance(frame, CapturedFrame):
            raise TypeError("frame must be CapturedFrame.")
        if frame.pixel_format is not PixelFormat.BGRA8:
            raise ValueError("text replacement requires a BGRA8 frame.")
        if not isinstance(pixel_rect, PixelRect):
            raise TypeError("pixel_rect must be PixelRect.")
        if pixel_rect.width != frame.width or pixel_rect.height != frame.height:
            raise ValueError("pixel_rect size must match frame size.")
        if not isinstance(lines, tuple) or any(
            not isinstance(line, OcrLine) for line in lines
        ):
            raise TypeError("lines must contain OcrLine values.")
        if isinstance(coordinate_scale, bool) or not isinstance(
            coordinate_scale,
            (int, float),
        ):
            raise TypeError("coordinate_scale must be a number.")
        scale = float(coordinate_scale)
        if not np.isfinite(scale) or scale <= 0:
            raise ValueError("coordinate_scale must be finite and positive.")
        if not lines:
            return None
        if frame.width * frame.height > _MAX_REPLACEMENT_PIXELS:
            return None

        started_ns = perf_counter_ns()
        pixels = np.frombuffer(frame.data, dtype=np.uint8).reshape(
            frame.height,
            frame.stride,
        )
        bgra = pixels[:, : frame.width * 4].reshape(
            frame.height,
            frame.width,
            4,
        ).copy()
        gray = cv2.cvtColor(bgra, cv2.COLOR_BGRA2GRAY)
        background = cv2.medianBlur(gray, 15)
        contrast = cv2.absdiff(gray, background)
        candidate_mask = np.where(contrast >= 18, 255, 0).astype(np.uint8)
        bounds_mask = np.zeros((frame.height, frame.width), dtype=np.uint8)
        mapped: list[tuple[int, int, int, int]] = []
        for line in lines:
            left = max(0, int(np.floor(line.bounds.left / scale)) - 2)
            top = max(0, int(np.floor(line.bounds.top / scale)) - 2)
            right = min(frame.width, int(np.ceil(line.bounds.right / scale)) + 2)
            bottom = min(frame.height, int(np.ceil(line.bounds.bottom / scale)) + 2)
            if right <= left or bottom <= top:
                continue
            mapped.append((left, top, right, bottom))
            bounds_mask[top:bottom, left:right] = 255
        if not mapped:
            return None

        mask = cv2.bitwise_and(candidate_mask, bounds_mask)
        mask = cv2.morphologyEx(
            mask,
            cv2.MORPH_CLOSE,
            np.ones((3, 3), dtype=np.uint8),
        )
        mask = cv2.dilate(mask, np.ones((3, 3), dtype=np.uint8), iterations=1)
        bounded_pixels = int(np.count_nonzero(bounds_mask))
        density = (
            0.0
            if bounded_pixels == 0
            else int(np.count_nonzero(mask)) / bounded_pixels
        )
        if not _MIN_MASK_DENSITY <= density <= _MAX_MASK_DENSITY:
            return None

        cleaned_bgr = cv2.inpaint(bgra[:, :, :3], mask, 3.0, cv2.INPAINT_TELEA)
        cleaned = np.empty_like(bgra)
        cleaned[:, :, :3] = cleaned_bgr
        cleaned[:, :, 3] = 255
        left = min(item[0] for item in mapped)
        top = min(item[1] for item in mapped)
        right = max(item[2] for item in mapped)
        bottom = max(item[3] for item in mapped)
        cleanup_ms = (perf_counter_ns() - started_ns) / 1_000_000
        return SourceVisualSnapshot(
            background=CapturedFrame(
                width=frame.width,
                height=frame.height,
                stride=frame.width * 4,
                data=cleaned.tobytes(),
                capture_ms=frame.capture_ms,
                pixel_format=PixelFormat.BGRA8,
            ),
            pixel_rect=pixel_rect,
            content_bounds=OcrBounds(
                left=float(left),
                top=float(top),
                right=float(right),
                bottom=float(bottom),
            ),
            cleanup_ms=cleanup_ms,
        )


class SessionTextReplacementCleaner:
    """Thread-safe session gate around the optional replacement experiment."""

    def __init__(self, cleaner: OpenCvTextReplacementCleaner | None = None) -> None:
        self._cleaner = cleaner or OpenCvTextReplacementCleaner()
        self._lock = Lock()
        self._enabled = False

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        if not isinstance(enabled, bool):
            raise TypeError("enabled must be a boolean.")
        with self._lock:
            self._enabled = enabled

    def clean(
        self,
        frame: CapturedFrame,
        pixel_rect: PixelRect,
        lines: tuple[OcrLine, ...],
        *,
        coordinate_scale: float,
    ) -> SourceVisualSnapshot | None:
        with self._lock:
            enabled = self._enabled
        if not enabled:
            return None
        return self._cleaner.clean(
            frame,
            pixel_rect,
            lines,
            coordinate_scale=coordinate_scale,
        )


__all__ = ["OpenCvTextReplacementCleaner", "SessionTextReplacementCleaner"]
