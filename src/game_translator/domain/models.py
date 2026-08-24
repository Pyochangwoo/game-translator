from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum


class RegionType(StrEnum):
    DIALOGUE = "DIALOGUE"
    CHOICE = "CHOICE"
    BATTLE = "BATTLE"
    DESCRIPTION = "DESCRIPTION"
    MENU = "MENU"
    CUSTOM = "CUSTOM"


class RelatedRelation(StrEnum):
    NEAR_SYNONYM = "NEAR_SYNONYM"
    ALTERNATIVE_EXPRESSION = "ALTERNATIVE_EXPRESSION"


class CapabilityState(StrEnum):
    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


class PixelFormat(StrEnum):
    """Pixel layout shared across capture providers and pure application code."""

    BGRA8 = "BGRA8"

    @property
    def bytes_per_pixel(self) -> int:
        return 4


@dataclass(frozen=True, slots=True)
class Availability:
    state: CapabilityState
    reason: str = ""

    @property
    def available(self) -> bool:
        return self.state is CapabilityState.AVAILABLE


@dataclass(frozen=True, slots=True)
class CapabilityReport:
    window_detection: Availability
    capture: Availability
    global_hotkeys: Availability
    system_tray: Availability


@dataclass(frozen=True, slots=True)
class NormalizedRect:
    x: float
    y: float
    width: float
    height: float

    def __post_init__(self) -> None:
        values = (self.x, self.y, self.width, self.height)
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            for value in values
        ):
            raise TypeError("정규화 좌표와 크기는 숫자여야 합니다.")
        if any(isinstance(value, float) and not math.isfinite(value) for value in values):
            raise ValueError("정규화 좌표와 크기는 유한한 값이어야 합니다.")
        if any(value < 0 or value > 1 for value in values):
            raise ValueError("정규화 좌표는 0과 1 사이여야 합니다.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("영역의 너비와 높이는 0보다 커야 합니다.")
        if self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("영역은 번역 대상 창 Client Area를 벗어날 수 없습니다.")


@dataclass(frozen=True, slots=True)
class PixelRect:
    """A positive pixel rectangle relative to a captured client frame."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        values = (self.x, self.y, self.width, self.height)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
            raise TypeError("픽셀 좌표와 크기는 정수여야 합니다.")
        if self.x < 0 or self.y < 0:
            raise ValueError("픽셀 좌표는 0 이상이어야 합니다.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("픽셀 영역의 너비와 높이는 0보다 커야 합니다.")

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height


@dataclass(frozen=True, slots=True)
class CapturedFrame:
    """Immutable, top-down image bytes captured from a game client area."""

    width: int
    height: int
    stride: int
    data: bytes
    capture_ms: float
    pixel_format: PixelFormat = PixelFormat.BGRA8

    def __post_init__(self) -> None:
        dimensions = (self.width, self.height, self.stride)
        if any(
            isinstance(value, bool) or not isinstance(value, int)
            for value in dimensions
        ):
            raise TypeError("프레임 크기와 stride는 정수여야 합니다.")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("프레임의 너비와 높이는 0보다 커야 합니다.")
        if not isinstance(self.pixel_format, PixelFormat):
            raise TypeError("pixel_format은 PixelFormat 값이어야 합니다.")
        minimum_stride = self.width * self.pixel_format.bytes_per_pixel
        if self.stride < minimum_stride:
            raise ValueError("stride는 한 행의 픽셀 데이터보다 작을 수 없습니다.")
        if not isinstance(self.data, bytes):
            raise TypeError("프레임 데이터는 immutable bytes여야 합니다.")
        expected_size = self.stride * self.height
        if len(self.data) != expected_size:
            raise ValueError(
                f"프레임 데이터 크기가 올바르지 않습니다: "
                f"expected={expected_size}, actual={len(self.data)}"
            )
        if isinstance(self.capture_ms, bool) or not isinstance(
            self.capture_ms, (int, float)
        ):
            raise TypeError("capture_ms는 숫자여야 합니다.")
        if not math.isfinite(self.capture_ms) or self.capture_ms < 0:
            raise ValueError("capture_ms는 0 이상의 유한한 값이어야 합니다.")
        object.__setattr__(self, "capture_ms", float(self.capture_ms))


@dataclass(frozen=True, slots=True)
class GameWindow:
    window_id: int
    process_id: int
    process_name: str
    window_class: str
    title: str
    client_x: int
    client_y: int
    client_width: int
    client_height: int
    minimized: bool
    dpi: int = 96
