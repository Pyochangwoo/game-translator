from __future__ import annotations

import cv2
import numpy as np

from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.domain.models import CapturedFrame, PixelRect
from game_translator.domain.ocr import OcrBounds, OcrLine
from game_translator.infrastructure.overlay import (
    OpenCvTextReplacementCleaner,
    SessionTextReplacementCleaner,
)


def _dialogue_frame() -> tuple[CapturedFrame, np.ndarray]:
    pixels = np.full((48, 112, 4), (48, 48, 48, 255), dtype=np.uint8)
    cv2.putText(
        pixels,
        "TEST",
        (12, 34),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (245, 245, 245, 255),
        2,
        cv2.LINE_8,
    )
    return (
        CapturedFrame(
            width=112,
            height=48,
            stride=112 * 4,
            data=pixels.tobytes(),
            capture_ms=2.5,
        ),
        pixels,
    )


def _line() -> OcrLine:
    return OcrLine("TEST", 0.96, OcrBounds(8, 8, 92, 40))


def test_cleaner_inpaints_glyph_candidates_without_mutating_input() -> None:
    frame, original_pixels = _dialogue_frame()
    original_data = frame.data
    pixel_rect = PixelRect(64, 288, frame.width, frame.height)

    snapshot = OpenCvTextReplacementCleaner().clean(
        frame,
        pixel_rect,
        (_line(),),
        coordinate_scale=1.0,
    )

    assert snapshot is not None
    assert snapshot.pixel_rect == pixel_rect
    assert snapshot.background is not frame
    assert snapshot.background.capture_ms == frame.capture_ms
    assert snapshot.cleanup_ms >= 0
    assert snapshot.content_bounds == OcrBounds(6, 6, 94, 42)
    assert frame.data == original_data

    cleaned = np.frombuffer(snapshot.background.data, dtype=np.uint8).reshape(
        frame.height,
        frame.width,
        4,
    )
    glyphs = original_pixels[:, :, 0] > 200
    assert cleaned[glyphs, :3].mean() < original_pixels[glyphs, :3].mean()
    assert np.array_equal(cleaned[:4, :4, :3], original_pixels[:4, :4, :3])
    assert np.all(cleaned[:, :, 3] == 255)


def test_cleaner_fails_closed_when_bounds_contain_no_text_mask() -> None:
    pixels = np.full((32, 64, 4), (72, 72, 72, 255), dtype=np.uint8)
    frame = CapturedFrame(64, 32, 64 * 4, pixels.tobytes(), 1.0)

    snapshot = OpenCvTextReplacementCleaner().clean(
        frame,
        PixelRect(10, 20, 64, 32),
        (OcrLine("No contrast", 0.9, OcrBounds(4, 4, 60, 28)),),
        coordinate_scale=1.0,
    )

    assert snapshot is None


def test_cleaner_fails_closed_before_processing_an_oversized_region() -> None:
    width = 2001
    height = 1000
    frame = CapturedFrame(
        width,
        height,
        width * 4,
        bytes((48, 48, 48, 255)) * (width * height),
        1.0,
    )

    snapshot = OpenCvTextReplacementCleaner().clean(
        frame,
        PixelRect(0, 0, width, height),
        (OcrLine("TEST", 0.9, OcrBounds(10, 10, 100, 50)),),
        coordinate_scale=1.0,
    )

    assert snapshot is None


class _RecordingCleaner:
    def __init__(self, result: SourceVisualSnapshot) -> None:
        self.result = result
        self.calls: list[
            tuple[CapturedFrame, PixelRect, tuple[OcrLine, ...], float]
        ] = []

    def clean(
        self,
        frame: CapturedFrame,
        pixel_rect: PixelRect,
        lines: tuple[OcrLine, ...],
        *,
        coordinate_scale: float,
    ) -> SourceVisualSnapshot:
        self.calls.append((frame, pixel_rect, lines, coordinate_scale))
        return self.result


def test_session_cleaner_is_disabled_by_default_and_delegates_only_when_enabled() -> None:
    frame, _ = _dialogue_frame()
    pixel_rect = PixelRect(64, 288, frame.width, frame.height)
    expected = SourceVisualSnapshot(
        background=frame,
        pixel_rect=pixel_rect,
        content_bounds=OcrBounds(6, 6, 94, 42),
        cleanup_ms=1.5,
    )
    delegate = _RecordingCleaner(expected)
    cleaner = SessionTextReplacementCleaner(delegate)

    assert cleaner.enabled is False
    assert (
        cleaner.clean(
            frame,
            pixel_rect,
            (_line(),),
            coordinate_scale=1.0,
        )
        is None
    )
    assert delegate.calls == []

    cleaner.set_enabled(True)

    assert cleaner.enabled is True
    assert (
        cleaner.clean(
            frame,
            pixel_rect,
            (_line(),),
            coordinate_scale=1.0,
        )
        is expected
    )
    assert delegate.calls == [(frame, pixel_rect, (_line(),), 1.0)]
