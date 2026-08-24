from __future__ import annotations

import time
from collections.abc import Callable

import cv2
import numpy as np

from game_translator.domain.models import CapturedFrame, PixelFormat
from game_translator.domain.ocr import (
    OcrError,
    OcrPixelFormat,
    OcrPreprocessOptions,
    PreparedOcrImage,
)

Clock = Callable[[], int]


class OpenCvOcrPreprocessor:
    """Convert a top-down BGRA frame into a tightly packed OCR image."""

    def __init__(self, *, perf_counter_ns: Clock = time.perf_counter_ns) -> None:
        self._perf_counter_ns = perf_counter_ns

    def preprocess(
        self,
        frame: CapturedFrame,
        options: OcrPreprocessOptions,
    ) -> PreparedOcrImage:
        if not isinstance(frame, CapturedFrame):
            raise TypeError("frame must be CapturedFrame.")
        if frame.pixel_format is not PixelFormat.BGRA8:
            raise OcrError("OpenCV OCR preprocessing requires a BGRA8 frame.")
        if not isinstance(options, OcrPreprocessOptions):
            raise TypeError("options must be OcrPreprocessOptions.")

        started_ns = self._perf_counter_ns()
        try:
            rows = np.frombuffer(frame.data, dtype=np.uint8).reshape(
                frame.height,
                frame.stride,
            )
            bgra = rows[:, : frame.width * 4].reshape(frame.height, frame.width, 4)

            target_width = max(1, round(frame.width * options.scale))
            target_height = max(1, round(frame.height * options.scale))
            if (target_width, target_height) != (frame.width, frame.height):
                interpolation = cv2.INTER_CUBIC if options.scale > 1 else cv2.INTER_AREA
                bgra = cv2.resize(
                    bgra,
                    (target_width, target_height),
                    interpolation=interpolation,
                )

            force_grayscale = options.grayscale or options.threshold is not None
            if force_grayscale:
                processed = cv2.cvtColor(bgra, cv2.COLOR_BGRA2GRAY)
                pixel_format = OcrPixelFormat.GRAY8
            else:
                processed = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
                pixel_format = OcrPixelFormat.BGR8

            if options.contrast != 1:
                centered = (processed.astype(np.float32) - 127.5) * options.contrast + 127.5
                processed = np.clip(centered, 0, 255).astype(np.uint8)
            if options.sharpen > 0:
                blurred = cv2.GaussianBlur(processed, (0, 0), sigmaX=1.0)
                processed = cv2.addWeighted(
                    processed,
                    1 + options.sharpen,
                    blurred,
                    -options.sharpen,
                    0,
                )
            if options.threshold is not None:
                _, processed = cv2.threshold(
                    processed,
                    options.threshold,
                    255,
                    cv2.THRESH_BINARY,
                )
            contiguous = np.ascontiguousarray(processed, dtype=np.uint8)
        except (cv2.error, TypeError, ValueError) as error:
            raise OcrError("OpenCV OCR preprocessing failed.") from error

        preprocess_ms = (self._perf_counter_ns() - started_ns) / 1_000_000
        height, width = contiguous.shape[:2]
        stride = width * pixel_format.bytes_per_pixel
        return PreparedOcrImage(
            width=width,
            height=height,
            stride=stride,
            data=contiguous.tobytes(),
            pixel_format=pixel_format,
            preprocess_ms=preprocess_ms,
        )
