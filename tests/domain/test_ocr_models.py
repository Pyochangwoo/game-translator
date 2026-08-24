from dataclasses import FrozenInstanceError, replace

import pytest

from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrModelVariant,
    OcrPixelFormat,
    OcrPreprocessOptions,
    OcrProviderResult,
    OcrRecognitionOptions,
    PreparedOcrImage,
)


def _bounds(**overrides: object) -> OcrBounds:
    values: dict[str, object] = {"left": 1, "top": 2, "right": 11, "bottom": 8}
    values.update(overrides)
    return OcrBounds(**values)  # type: ignore[arg-type]


def _line(**overrides: object) -> OcrLine:
    values: dict[str, object] = {
        "text": "Hello",
        "confidence": 0.9,
        "bounds": _bounds(),
    }
    values.update(overrides)
    return OcrLine(**values)  # type: ignore[arg-type]


def _image(**overrides: object) -> PreparedOcrImage:
    values: dict[str, object] = {
        "width": 2,
        "height": 2,
        "stride": 6,
        "data": bytes(12),
        "pixel_format": OcrPixelFormat.BGR8,
        "preprocess_ms": 1.25,
    }
    values.update(overrides)
    return PreparedOcrImage(**values)  # type: ignore[arg-type]


def test_ocr_geometry_and_line_are_immutable_and_normalized() -> None:
    bounds = _bounds()
    line = _line(confidence=1)

    assert (bounds.width, bounds.height, bounds.center_y) == (10.0, 6.0, 5.0)
    assert line.confidence == 1.0
    with pytest.raises(FrozenInstanceError):
        line.text = "changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("overrides", "error_type"),
    [
        ({"left": True}, TypeError),
        ({"top": "0"}, TypeError),
        ({"right": float("nan")}, ValueError),
        ({"bottom": float("inf")}, ValueError),
        ({"left": -1}, ValueError),
        ({"right": 1}, ValueError),
        ({"bottom": 2}, ValueError),
    ],
)
def test_ocr_bounds_reject_invalid_geometry(
    overrides: dict[str, object],
    error_type: type[Exception],
) -> None:
    with pytest.raises(error_type):
        _bounds(**overrides)


@pytest.mark.parametrize(
    ("overrides", "error_type"),
    [
        ({"text": 1}, TypeError),
        ({"text": " \t"}, ValueError),
        ({"confidence": True}, TypeError),
        ({"confidence": float("nan")}, ValueError),
        ({"confidence": -0.01}, ValueError),
        ({"confidence": 1.01}, ValueError),
        ({"bounds": object()}, TypeError),
    ],
)
def test_ocr_line_rejects_invalid_text_score_or_bounds(
    overrides: dict[str, object],
    error_type: type[Exception],
) -> None:
    with pytest.raises(error_type):
        _line(**overrides)


def test_preprocess_threshold_has_explicit_off_and_closed_integer_range() -> None:
    assert OcrPreprocessOptions(threshold=None).threshold is None
    assert OcrPreprocessOptions(threshold=0).threshold == 0
    assert OcrPreprocessOptions(threshold=255).threshold == 255

    for value in (True, 1.5, "100"):
        with pytest.raises(TypeError):
            OcrPreprocessOptions(threshold=value)  # type: ignore[arg-type]
    for value in (-1, 256):
        with pytest.raises(ValueError):
            OcrPreprocessOptions(threshold=value)


@pytest.mark.parametrize(
    "options",
    [
        {"scale": True},
        {"scale": 0.1},
        {"scale": 9},
        {"grayscale": 1},
        {"contrast": 0},
        {"contrast": float("inf")},
        {"sharpen": -1},
        {"sharpen": 6},
    ],
)
def test_preprocess_options_reject_invalid_values(options: dict[str, object]) -> None:
    with pytest.raises((TypeError, ValueError)):
        OcrPreprocessOptions(**options)  # type: ignore[arg-type]


def test_recognition_options_validate_model_and_confidence_threshold() -> None:
    options = OcrRecognitionOptions(
        model=OcrModelVariant.TINY,
        confidence_threshold=0,
    )

    assert options.confidence_threshold == 0.0
    assert OcrRecognitionOptions(confidence_threshold=1).confidence_threshold == 1.0
    for value in (True, "0.5"):
        with pytest.raises(TypeError):
            OcrRecognitionOptions(confidence_threshold=value)  # type: ignore[arg-type]
    for value in (-0.01, 1.01, float("nan")):
        with pytest.raises(ValueError):
            OcrRecognitionOptions(confidence_threshold=value)
    with pytest.raises(TypeError):
        OcrRecognitionOptions(model="small")  # type: ignore[arg-type]


def test_prepared_image_validates_format_stride_data_and_latency() -> None:
    gray = _image(
        width=2,
        height=2,
        stride=2,
        data=bytes(4),
        pixel_format=OcrPixelFormat.GRAY8,
        preprocess_ms=0,
    )

    assert gray.preprocess_ms == 0.0
    assert OcrPixelFormat.GRAY8.bytes_per_pixel == 1
    assert OcrPixelFormat.BGR8.bytes_per_pixel == 3
    for overrides, error_type in (
        ({"width": True}, TypeError),
        ({"height": 0}, ValueError),
        ({"stride": 5}, ValueError),
        ({"data": bytes(11)}, ValueError),
        ({"data": bytearray(12)}, TypeError),
        ({"pixel_format": "BGR8"}, TypeError),
        ({"preprocess_ms": -1}, ValueError),
    ):
        with pytest.raises(error_type):
            _image(**overrides)


def test_provider_result_requires_immutable_lines_and_finite_timings() -> None:
    result = OcrProviderResult(lines=(_line(),), ocr_ms=2, model_load_ms=3)

    assert (result.ocr_ms, result.model_load_ms) == (2.0, 3.0)
    with pytest.raises(TypeError):
        replace(result, lines=[_line()])  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        replace(result, ocr_ms=float("nan"))
    with pytest.raises(ValueError):
        replace(result, model_load_ms=-1)
