from dataclasses import FrozenInstanceError

import pytest

from game_translator.domain import CapturedFrame, NormalizedRect, PixelFormat, PixelRect


def _frame(**overrides: object) -> CapturedFrame:
    values: dict[str, object] = {
        "width": 2,
        "height": 2,
        "stride": 8,
        "data": bytes(16),
        "capture_ms": 4.25,
        "pixel_format": PixelFormat.BGRA8,
    }
    values.update(overrides)
    return CapturedFrame(**values)  # type: ignore[arg-type]


def test_captured_frame_is_immutable_and_normalizes_numeric_latency() -> None:
    frame = _frame(capture_ms=4)

    assert frame.capture_ms == 4.0
    assert isinstance(frame.capture_ms, float)
    with pytest.raises(FrozenInstanceError):
        frame.width = 3  # type: ignore[misc]


@pytest.mark.parametrize("field", ["width", "height", "stride"])
@pytest.mark.parametrize("value", [True, 1.5, "4"])
def test_captured_frame_rejects_non_integer_dimensions(
    field: str,
    value: object,
) -> None:
    with pytest.raises(TypeError):
        _frame(**{field: value})


@pytest.mark.parametrize(
    ("overrides", "error_type"),
    [
        ({"width": 0}, ValueError),
        ({"height": -1}, ValueError),
        ({"stride": 7}, ValueError),
        ({"data": bytes(15)}, ValueError),
        ({"data": bytearray(16)}, TypeError),
        ({"capture_ms": -0.01}, ValueError),
        ({"capture_ms": float("nan")}, ValueError),
        ({"capture_ms": float("inf")}, ValueError),
        ({"capture_ms": True}, TypeError),
        ({"pixel_format": "BGRA8"}, TypeError),
    ],
)
def test_captured_frame_rejects_invalid_storage_and_latency(
    overrides: dict[str, object],
    error_type: type[Exception],
) -> None:
    with pytest.raises(error_type):
        _frame(**overrides)


def test_captured_frame_allows_row_padding_when_size_matches_stride() -> None:
    frame = _frame(stride=12, data=bytes(24))

    assert frame.stride == 12
    assert PixelFormat.BGRA8.bytes_per_pixel == 4


@pytest.mark.parametrize("value", [True, "0.1", None, object()])
def test_normalized_rect_rejects_non_numeric_values(value: object) -> None:
    with pytest.raises(TypeError):
        NormalizedRect(x=value, y=0.0, width=0.5, height=0.5)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_normalized_rect_rejects_non_finite_values(value: float) -> None:
    with pytest.raises(ValueError, match="유한"):
        NormalizedRect(x=value, y=0.0, width=0.5, height=0.5)


@pytest.mark.parametrize(
    "overrides",
    [
        {"x": -1},
        {"y": -1},
        {"width": 0},
        {"height": 0},
    ],
)
def test_pixel_rect_rejects_non_positive_or_negative_geometry(
    overrides: dict[str, int],
) -> None:
    values = {"x": 0, "y": 0, "width": 4, "height": 3}
    values.update(overrides)

    with pytest.raises(ValueError):
        PixelRect(**values)


@pytest.mark.parametrize("field", ["x", "y", "width", "height"])
@pytest.mark.parametrize("value", [True, 1.5, "1"])
def test_pixel_rect_rejects_non_integer_values(field: str, value: object) -> None:
    values: dict[str, object] = {"x": 0, "y": 0, "width": 4, "height": 3}
    values[field] = value

    with pytest.raises(TypeError):
        PixelRect(**values)  # type: ignore[arg-type]


def test_pixel_rect_exposes_exclusive_edges() -> None:
    rect = PixelRect(x=2, y=3, width=4, height=5)

    assert rect.right == 6
    assert rect.bottom == 8
