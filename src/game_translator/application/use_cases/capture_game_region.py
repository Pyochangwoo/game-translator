from __future__ import annotations

import math
from dataclasses import dataclass
from time import perf_counter_ns

from game_translator.application.ports.capture import CaptureProvider
from game_translator.domain.errors import CaptureError, WindowMinimizedError
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelFormat,
    PixelRect,
)

BLACK_LUMINANCE_THRESHOLD = 8
BLACK_PIXEL_RATIO = 0.98
BLACK_SAMPLE_LIMIT = 20_000


@dataclass(frozen=True, slots=True)
class CaptureResult:
    frame: CapturedFrame
    pixel_rect: PixelRect
    black_frame: bool
    capture_ms: float
    crop_ms: float


class CaptureGameRegion:
    """Capture a full game client and optionally crop a normalized region."""

    def __init__(self, provider: CaptureProvider) -> None:
        self._provider = provider

    def execute(
        self,
        window: GameWindow,
        region: NormalizedRect | None = None,
    ) -> CaptureResult:
        if window.minimized:
            raise WindowMinimizedError

        capture_region = getattr(self._provider, "capture_region", None)
        if region is not None and callable(capture_region):
            source = capture_region(window, region)
            if source.pixel_format is not PixelFormat.BGRA8:
                raise CaptureError("CaptureProvider는 BGRA8 프레임을 반환해야 합니다.")
            pixel_rect = _to_window_pixel_rect(window, region)
            return CaptureResult(
                frame=source,
                pixel_rect=pixel_rect,
                black_frame=_is_zero_bgr_frame(source),
                capture_ms=source.capture_ms,
                crop_ms=0.0,
            )

        source = self._provider.capture_client(window)
        if source.pixel_format is not PixelFormat.BGRA8:
            raise CaptureError("CaptureProvider는 BGRA8 프레임을 반환해야 합니다.")
        crop_started_ns = perf_counter_ns()
        pixel_rect = _to_pixel_rect(source, region)
        frame = _crop_bgra(source, pixel_rect)
        crop_ms = (perf_counter_ns() - crop_started_ns) / 1_000_000

        return CaptureResult(
            frame=frame,
            pixel_rect=pixel_rect,
            black_frame=_is_black_frame(source),
            capture_ms=source.capture_ms,
            crop_ms=crop_ms,
        )


def _to_pixel_rect(
    frame: CapturedFrame,
    region: NormalizedRect | None,
) -> PixelRect:
    if region is None:
        return PixelRect(x=0, y=0, width=frame.width, height=frame.height)

    left = math.floor(region.x * frame.width)
    top = math.floor(region.y * frame.height)
    right = math.ceil((region.x + region.width) * frame.width)
    bottom = math.ceil((region.y + region.height) * frame.height)

    left = min(max(left, 0), frame.width - 1)
    top = min(max(top, 0), frame.height - 1)
    right = min(max(right, left + 1), frame.width)
    bottom = min(max(bottom, top + 1), frame.height)
    return PixelRect(x=left, y=top, width=right - left, height=bottom - top)


def _to_window_pixel_rect(
    window: GameWindow,
    region: NormalizedRect,
) -> PixelRect:
    left = math.floor(region.x * window.client_width)
    top = math.floor(region.y * window.client_height)
    right = math.ceil((region.x + region.width) * window.client_width)
    bottom = math.ceil((region.y + region.height) * window.client_height)
    left = min(max(left, 0), window.client_width - 1)
    top = min(max(top, 0), window.client_height - 1)
    right = min(max(right, left + 1), window.client_width)
    bottom = min(max(bottom, top + 1), window.client_height)
    return PixelRect(left, top, right - left, bottom - top)


def _crop_bgra(frame: CapturedFrame, rect: PixelRect) -> CapturedFrame:
    if rect == PixelRect(x=0, y=0, width=frame.width, height=frame.height):
        return frame

    bytes_per_pixel = PixelFormat.BGRA8.bytes_per_pixel
    cropped_stride = rect.width * bytes_per_pixel
    rows = []
    row_start_offset = rect.x * bytes_per_pixel
    for y in range(rect.y, rect.bottom):
        source_start = (y * frame.stride) + row_start_offset
        rows.append(frame.data[source_start : source_start + cropped_stride])
    return CapturedFrame(
        width=rect.width,
        height=rect.height,
        stride=cropped_stride,
        data=b"".join(rows),
        capture_ms=frame.capture_ms,
        pixel_format=frame.pixel_format,
    )


def _is_black_frame(frame: CapturedFrame) -> bool:
    pixel_count = frame.width * frame.height
    sample_count = min(pixel_count, BLACK_SAMPLE_LIMIT)
    black_pixels = 0
    # Walk a deterministic permutation with a step coprime to the pixel count.
    # This visits every phase of periodic/striped content instead of repeatedly
    # sampling only one phase as fixed-step or fixed-midpoint grids can do.
    sample_step = 1
    sample_start = 0
    if sample_count < pixel_count:
        sample_step = 0x9E3779B1 % pixel_count or 1
        while math.gcd(sample_step, pixel_count) != 1:
            sample_step += 1
        sample_start = (
            (frame.width * 0x85EBCA6B) ^ (frame.height * 0xC2B2AE35)
        ) % pixel_count
    for sample_index in range(sample_count):
        pixel_index = (sample_start + (sample_index * sample_step)) % pixel_count
        y, x = divmod(pixel_index, frame.width)
        offset = (y * frame.stride) + (x * PixelFormat.BGRA8.bytes_per_pixel)
        blue, green, red = frame.data[offset : offset + 3]
        luminance = (29 * blue + 150 * green + 77 * red) >> 8
        black_pixels += luminance <= BLACK_LUMINANCE_THRESHOLD
    return black_pixels / sample_count >= BLACK_PIXEL_RATIO


def _is_zero_bgr_frame(frame: CapturedFrame) -> bool:
    pixel_count = frame.width * frame.height
    sample_count = min(pixel_count, BLACK_SAMPLE_LIMIT)
    for sample_index in range(sample_count):
        pixel_index = (sample_index * pixel_count) // sample_count
        y, x = divmod(pixel_index, frame.width)
        offset = (y * frame.stride) + (x * PixelFormat.BGRA8.bytes_per_pixel)
        if any(frame.data[offset : offset + 3]):
            return False
    return True
