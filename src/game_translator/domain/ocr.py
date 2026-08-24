from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum


class OcrError(RuntimeError):
    """Base error for OCR preprocessing or inference failures."""


class OcrModelVariant(StrEnum):
    SMALL = "PP-OCRv6-small"
    TINY = "PP-OCRv6-tiny"


class OcrPixelFormat(StrEnum):
    GRAY8 = "GRAY8"
    BGR8 = "BGR8"

    @property
    def bytes_per_pixel(self) -> int:
        return 1 if self is OcrPixelFormat.GRAY8 else 3


class OcrStatus(StrEnum):
    OK = "OK"
    EMPTY = "EMPTY"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"


def _finite_number(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{field_name} must be finite.")
    return numeric


def _non_negative_ms(value: object, field_name: str) -> float:
    numeric = _finite_number(value, field_name)
    if numeric < 0:
        raise ValueError(f"{field_name} must be zero or greater.")
    return numeric


@dataclass(frozen=True, slots=True)
class OcrBounds:
    left: float
    top: float
    right: float
    bottom: float

    def __post_init__(self) -> None:
        left = _finite_number(self.left, "left")
        top = _finite_number(self.top, "top")
        right = _finite_number(self.right, "right")
        bottom = _finite_number(self.bottom, "bottom")
        if left < 0 or top < 0:
            raise ValueError("OCR bounds coordinates must be non-negative.")
        if right <= left or bottom <= top:
            raise ValueError("OCR bounds must have positive width and height.")
        object.__setattr__(self, "left", left)
        object.__setattr__(self, "top", top)
        object.__setattr__(self, "right", right)
        object.__setattr__(self, "bottom", bottom)

    @property
    def width(self) -> float:
        return self.right - self.left

    @property
    def height(self) -> float:
        return self.bottom - self.top

    @property
    def center_y(self) -> float:
        return (self.top + self.bottom) / 2


@dataclass(frozen=True, slots=True)
class OcrLine:
    text: str
    confidence: float
    bounds: OcrBounds

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError("OCR line text must be a string.")
        if not self.text.strip():
            raise ValueError("OCR line text must not be empty.")
        confidence = _finite_number(self.confidence, "confidence")
        if not 0 <= confidence <= 1:
            raise ValueError("OCR confidence must be between 0 and 1.")
        if not isinstance(self.bounds, OcrBounds):
            raise TypeError("bounds must be OcrBounds.")
        object.__setattr__(self, "confidence", confidence)


@dataclass(frozen=True, slots=True)
class OcrPreprocessOptions:
    scale: float = 2.0
    grayscale: bool = True
    contrast: float = 1.0
    threshold: int | None = None
    sharpen: float = 0.0

    def __post_init__(self) -> None:
        scale = _finite_number(self.scale, "scale")
        contrast = _finite_number(self.contrast, "contrast")
        sharpen = _finite_number(self.sharpen, "sharpen")
        if not 0.25 <= scale <= 8:
            raise ValueError("OCR scale must be between 0.25 and 8.")
        if not isinstance(self.grayscale, bool):
            raise TypeError("grayscale must be a boolean.")
        if not 0.1 <= contrast <= 4:
            raise ValueError("OCR contrast must be between 0.1 and 4.")
        if not 0 <= sharpen <= 5:
            raise ValueError("OCR sharpen strength must be between 0 and 5.")
        if self.threshold is not None:
            if isinstance(self.threshold, bool) or not isinstance(self.threshold, int):
                raise TypeError("OCR threshold must be an integer or None.")
            if not 0 <= self.threshold <= 255:
                raise ValueError("OCR threshold must be between 0 and 255.")
        object.__setattr__(self, "scale", scale)
        object.__setattr__(self, "contrast", contrast)
        object.__setattr__(self, "sharpen", sharpen)


@dataclass(frozen=True, slots=True)
class OcrRecognitionOptions:
    model: OcrModelVariant = OcrModelVariant.SMALL
    confidence_threshold: float = 0.5
    preprocess: OcrPreprocessOptions = field(default_factory=OcrPreprocessOptions)

    def __post_init__(self) -> None:
        if not isinstance(self.model, OcrModelVariant):
            raise TypeError("model must be OcrModelVariant.")
        threshold = _finite_number(self.confidence_threshold, "confidence_threshold")
        if not 0 <= threshold <= 1:
            raise ValueError("confidence_threshold must be between 0 and 1.")
        if not isinstance(self.preprocess, OcrPreprocessOptions):
            raise TypeError("preprocess must be OcrPreprocessOptions.")
        object.__setattr__(self, "confidence_threshold", threshold)


@dataclass(frozen=True, slots=True)
class PreparedOcrImage:
    width: int
    height: int
    stride: int
    data: bytes
    pixel_format: OcrPixelFormat
    preprocess_ms: float

    def __post_init__(self) -> None:
        dimensions = (self.width, self.height, self.stride)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in dimensions):
            raise TypeError("OCR image dimensions and stride must be integers.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("OCR image width and height must be positive.")
        if not isinstance(self.pixel_format, OcrPixelFormat):
            raise TypeError("pixel_format must be OcrPixelFormat.")
        minimum_stride = self.width * self.pixel_format.bytes_per_pixel
        if self.stride < minimum_stride:
            raise ValueError("OCR image stride is smaller than its pixel row.")
        if not isinstance(self.data, bytes):
            raise TypeError("OCR image data must be immutable bytes.")
        expected_size = self.stride * self.height
        if len(self.data) != expected_size:
            raise ValueError(
                "OCR image data size is invalid: "
                f"expected={expected_size}, actual={len(self.data)}"
            )
        object.__setattr__(
            self,
            "preprocess_ms",
            _non_negative_ms(self.preprocess_ms, "preprocess_ms"),
        )


@dataclass(frozen=True, slots=True)
class OcrProviderResult:
    lines: tuple[OcrLine, ...]
    ocr_ms: float
    model_load_ms: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.lines, tuple) or any(
            not isinstance(line, OcrLine) for line in self.lines
        ):
            raise TypeError("lines must be a tuple of OcrLine values.")
        object.__setattr__(self, "ocr_ms", _non_negative_ms(self.ocr_ms, "ocr_ms"))
        object.__setattr__(
            self,
            "model_load_ms",
            _non_negative_ms(self.model_load_ms, "model_load_ms"),
        )
