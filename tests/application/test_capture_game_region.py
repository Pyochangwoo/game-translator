from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from game_translator.application.ports import CaptureProvider
from game_translator.application.use_cases import (
    BLACK_LUMINANCE_THRESHOLD,
    BLACK_PIXEL_RATIO,
    BLACK_SAMPLE_LIMIT,
    CaptureGameRegion,
)
from game_translator.domain import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelFormat,
    PixelRect,
    WindowMinimizedError,
)


class FakeCaptureProvider:
    def __init__(self, frame: CapturedFrame) -> None:
        self.frame = frame
        self.windows: list[GameWindow] = []

    def capture_client(self, window: GameWindow) -> CapturedFrame:
        self.windows.append(window)
        return self.frame


class FakeRegionCaptureProvider:
    def __init__(self, frame: CapturedFrame) -> None:
        self.frame = frame
        self.calls: list[tuple[GameWindow, NormalizedRect]] = []

    def capture_client(self, _window: GameWindow) -> CapturedFrame:
        raise AssertionError("Region-aware capture must bypass the full client path")

    def capture_region(
        self,
        window: GameWindow,
        region: NormalizedRect,
    ) -> CapturedFrame:
        self.calls.append((window, region))
        return self.frame


def _window(**overrides: object) -> GameWindow:
    values: dict[str, object] = {
        "window_id": 101,
        "process_id": 55,
        "process_name": "Game.exe",
        "window_class": "RGSS Player",
        "title": "Pokémon Insurgence",
        "client_x": 10,
        "client_y": 20,
        "client_width": 4,
        "client_height": 3,
        "minimized": False,
        "dpi": 96,
    }
    values.update(overrides)
    return GameWindow(**values)  # type: ignore[arg-type]


def _pixel(blue: int, green: int, red: int, alpha: int = 0) -> bytes:
    return bytes((blue, green, red, alpha))


def _solid_frame(
    width: int,
    height: int,
    pixel: bytes,
    *,
    capture_ms: float = 6.5,
) -> CapturedFrame:
    return CapturedFrame(
        width=width,
        height=height,
        stride=width * 4,
        data=pixel * (width * height),
        capture_ms=capture_ms,
    )


def test_capture_provider_protocol_is_satisfied_structurally() -> None:
    provider: CaptureProvider = FakeCaptureProvider(
        _solid_frame(1, 1, _pixel(255, 255, 255))
    )

    assert provider.capture_client(_window()).width == 1


def test_full_client_capture_preserves_provider_frame_and_latency() -> None:
    source = _solid_frame(4, 3, _pixel(20, 30, 40), capture_ms=12.75)
    provider = FakeCaptureProvider(source)

    result = CaptureGameRegion(provider).execute(_window())

    assert provider.windows == [_window()]
    assert result.frame is source
    assert result.pixel_rect == PixelRect(x=0, y=0, width=4, height=3)
    assert result.capture_ms == 12.75
    assert result.crop_ms >= 0
    assert result.black_frame is False
    with pytest.raises(FrozenInstanceError):
        result.black_frame = True  # type: ignore[misc]


def test_region_aware_provider_captures_only_roi_without_second_crop() -> None:
    region = NormalizedRect(0.25, 0.0, 0.5, 2 / 3)
    roi = _solid_frame(2, 2, _pixel(1, 1, 1), capture_ms=2.5)
    provider = FakeRegionCaptureProvider(roi)

    result = CaptureGameRegion(provider).execute(_window(), region)

    assert provider.calls == [(_window(), region)]
    assert result.frame is roi
    assert result.pixel_rect == PixelRect(1, 0, 2, 2)
    assert result.capture_ms == 2.5
    assert result.crop_ms == 0
    assert result.black_frame is False


def test_minimized_window_is_rejected_before_provider_is_called() -> None:
    provider = FakeCaptureProvider(_solid_frame(1, 1, _pixel(1, 1, 1)))

    with pytest.raises(WindowMinimizedError, match="최소화"):
        CaptureGameRegion(provider).execute(_window(minimized=True))

    assert provider.windows == []


def test_normalized_crop_uses_floor_for_origin_and_ceil_for_far_edge() -> None:
    width = 5
    height = 4
    padding = b"PAD!"
    rows = []
    for y in range(height):
        rows.append(b"".join(_pixel(x, y, x + y, 255) for x in range(width)) + padding)
    source = CapturedFrame(
        width=width,
        height=height,
        stride=(width * 4) + len(padding),
        data=b"".join(rows),
        capture_ms=3.0,
        pixel_format=PixelFormat.BGRA8,
    )
    region = NormalizedRect(x=0.21, y=0.26, width=0.4, height=0.49)

    result = CaptureGameRegion(FakeCaptureProvider(source)).execute(_window(), region)

    assert result.pixel_rect == PixelRect(x=1, y=1, width=3, height=2)
    assert result.frame.width == 3
    assert result.frame.height == 2
    assert result.frame.stride == 12
    assert result.frame.data == b"".join(
        _pixel(x, y, x + y, 255) for y in (1, 2) for x in (1, 2, 3)
    )
    assert padding not in result.frame.data


def test_tiny_edge_region_is_clamped_to_at_least_one_pixel() -> None:
    source = _solid_frame(3, 2, _pixel(50, 50, 50))
    region = NormalizedRect(x=0.999, y=0.999, width=0.001, height=0.001)

    result = CaptureGameRegion(FakeCaptureProvider(source)).execute(_window(), region)

    assert result.pixel_rect == PixelRect(x=2, y=1, width=1, height=1)
    assert result.frame.width == result.frame.height == 1


def test_black_frame_detection_ignores_alpha_and_honours_luminance_boundary() -> None:
    dark_at_boundary = _pixel(
        BLACK_LUMINANCE_THRESHOLD,
        BLACK_LUMINANCE_THRESHOLD,
        BLACK_LUMINANCE_THRESHOLD,
        255,
    )
    just_visible = _pixel(
        BLACK_LUMINANCE_THRESHOLD + 1,
        BLACK_LUMINANCE_THRESHOLD + 1,
        BLACK_LUMINANCE_THRESHOLD + 1,
        0,
    )

    dark = CaptureGameRegion(FakeCaptureProvider(_solid_frame(4, 4, dark_at_boundary)))
    visible = CaptureGameRegion(FakeCaptureProvider(_solid_frame(4, 4, just_visible)))

    assert dark.execute(_window()).black_frame is True
    assert visible.execute(_window()).black_frame is False


def test_black_frame_detection_uses_explicit_ratio() -> None:
    pixel_count = 100
    required_black = int(pixel_count * BLACK_PIXEL_RATIO)
    black = _pixel(0, 0, 0)
    visible = _pixel(255, 255, 255)
    at_threshold = CapturedFrame(
        width=10,
        height=10,
        stride=40,
        data=(black * required_black) + (visible * (pixel_count - required_black)),
        capture_ms=1,
    )
    below_threshold = replace(
        at_threshold,
        data=(black * (required_black - 1))
        + (visible * (pixel_count - required_black + 1)),
    )

    assert CaptureGameRegion(FakeCaptureProvider(at_threshold)).execute(
        _window()
    ).black_frame is True
    assert CaptureGameRegion(FakeCaptureProvider(below_threshold)).execute(
        _window()
    ).black_frame is False


def test_black_frame_detection_checks_full_client_not_a_dark_crop() -> None:
    black = _pixel(0, 0, 0)
    visible = _pixel(255, 255, 255)
    source = CapturedFrame(
        width=4,
        height=2,
        stride=16,
        data=(black * 2) + (visible * 2) + (visible * 4),
        capture_ms=1,
    )
    dark_left_half = NormalizedRect(x=0, y=0, width=0.5, height=0.5)

    result = CaptureGameRegion(FakeCaptureProvider(source)).execute(
        _window(), dark_left_half
    )

    assert result.frame.data == black * 2
    assert result.black_frame is False


@pytest.mark.parametrize(
    "pixel_count",
    [BLACK_SAMPLE_LIMIT + 2, BLACK_SAMPLE_LIMIT * 2],
)
def test_black_sampling_does_not_alias_alternating_visible_pixels(
    pixel_count: int,
) -> None:
    black = _pixel(0, 0, 0)
    white = _pixel(255, 255, 255)
    data = b"".join(black if index % 2 == 0 else white for index in range(pixel_count))
    frame = CapturedFrame(
        width=pixel_count,
        height=1,
        stride=pixel_count * 4,
        data=data,
        capture_ms=1,
    )

    result = CaptureGameRegion(FakeCaptureProvider(frame)).execute(_window())

    assert result.black_frame is False
