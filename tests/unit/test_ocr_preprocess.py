from __future__ import annotations

import numpy as np
import pytest

from game_translator.domain.models import CapturedFrame
from game_translator.domain.ocr import OcrPixelFormat, OcrPreprocessOptions
from game_translator.infrastructure.ocr.preprocess import OpenCvOcrPreprocessor


def _frame(
    *,
    width: int = 2,
    height: int = 1,
    stride: int = 12,
    data: bytes = bytes((1, 2, 3, 4, 5, 6, 7, 8, 99, 98, 97, 96)),
) -> CapturedFrame:
    return CapturedFrame(
        width=width,
        height=height,
        stride=stride,
        data=data,
        capture_ms=1,
    )


def test_preprocess_honors_capture_stride_and_removes_bgra_alpha() -> None:
    ticks = iter((1_000_000, 3_500_000))
    source = _frame()
    result = OpenCvOcrPreprocessor(
        perf_counter_ns=ticks.__next__,
    ).preprocess(
        source,
        OcrPreprocessOptions(
            scale=1,
            grayscale=False,
            contrast=1,
            threshold=None,
            sharpen=0,
        ),
    )

    assert (result.width, result.height, result.stride) == (2, 1, 6)
    assert result.pixel_format is OcrPixelFormat.BGR8
    assert result.data == bytes((1, 2, 3, 5, 6, 7))
    assert result.preprocess_ms == 2.5
    assert source.data[-4:] == bytes((99, 98, 97, 96))


def test_threshold_forces_grayscale_and_scale_produces_binary_pixels() -> None:
    black = bytes((0, 0, 0, 255))
    white = bytes((255, 255, 255, 255))
    source = _frame(width=2, height=1, stride=8, data=black + white)
    result = OpenCvOcrPreprocessor(
        perf_counter_ns=iter((0, 1_000_000)).__next__,
    ).preprocess(
        source,
        OcrPreprocessOptions(
            scale=2,
            grayscale=False,
            contrast=1,
            threshold=127,
            sharpen=0,
        ),
    )

    assert (result.width, result.height, result.stride) == (4, 2, 4)
    assert result.pixel_format is OcrPixelFormat.GRAY8
    assert set(result.data) <= {0, 255}


def test_contrast_and_sharpen_return_tightly_packed_immutable_gray_image() -> None:
    values = np.array([[80, 120], [160, 200]], dtype=np.uint8)
    bgra = np.dstack((values, values, values, np.full_like(values, 255)))
    source = _frame(width=2, height=2, stride=8, data=bgra.tobytes())

    result = OpenCvOcrPreprocessor(
        perf_counter_ns=iter((0, 0)).__next__,
    ).preprocess(
        source,
        OcrPreprocessOptions(
            scale=1,
            grayscale=True,
            contrast=1.5,
            sharpen=1,
        ),
    )

    assert result.pixel_format is OcrPixelFormat.GRAY8
    assert (result.stride, len(result.data)) == (2, 4)
    assert isinstance(result.data, bytes)
    assert result.data != values.tobytes()


def test_preprocessor_validates_boundary_types() -> None:
    preprocessor = OpenCvOcrPreprocessor()

    with pytest.raises(TypeError):
        preprocessor.preprocess(object(), OcrPreprocessOptions())  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        preprocessor.preprocess(_frame(), object())  # type: ignore[arg-type]
