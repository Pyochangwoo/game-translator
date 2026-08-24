from __future__ import annotations

import ctypes
import importlib
import math
import time
from collections.abc import Callable
from contextlib import ExitStack
from ctypes import wintypes
from threading import Lock
from types import ModuleType

from game_translator.domain.errors import CaptureError, WindowMinimizedError
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelFormat,
    PixelRect,
)

_BI_RGB = 0
_DIB_RGB_COLORS = 0
_PW_CLIENTONLY = 0x00000001
# This flag asks modern composited applications to render their complete visual
# content.  It is needed for Chromium/DirectComposition surfaces whose Client
# DC exists but contains only zero-valued pixels when copied with BitBlt.
_PW_RENDERFULLCONTENT = 0x00000002
_ZERO_FRAME_SAMPLE_LIMIT = 20_000

BitmapReader = Callable[[int, int, int, int], bytes]
Clock = Callable[[], int]
PrintWindow = Callable[[int, int, int], int]


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _default_capture_error_types(
    *native_modules: object,
) -> tuple[type[Exception], ...]:
    error_types: list[type[Exception]] = [OSError, RuntimeError]
    try:
        pywintypes = importlib.import_module("pywintypes")
    except ImportError:
        pass
    else:
        error_types.append(pywintypes.error)

    for native_module in native_modules:
        native_error = getattr(native_module, "error", None)
        if (
            isinstance(native_error, type)
            and issubclass(native_error, Exception)
            and native_error not in error_types
        ):
            error_types.append(native_error)
    return tuple(error_types)


def _load_get_dibits() -> Callable[..., int]:
    try:
        get_dibits = ctypes.WinDLL("gdi32", use_last_error=True).GetDIBits
    except (AttributeError, OSError) as exc:
        raise CaptureError("Windows GDI 픽셀 읽기 기능을 초기화하지 못했습니다.") from exc
    get_dibits.argtypes = (
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
        ctypes.POINTER(_BitmapInfoHeader),
        wintypes.UINT,
    )
    get_dibits.restype = ctypes.c_int
    return get_dibits


def _load_print_window() -> PrintWindow:
    try:
        print_window = ctypes.WinDLL("user32", use_last_error=True).PrintWindow
    except (AttributeError, OSError) as exc:
        raise CaptureError("Windows 창 렌더링 캡처를 초기화하지 못했습니다.") from exc
    print_window.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
    print_window.restype = wintypes.BOOL
    return print_window


def _is_zero_bgr_frame(data: bytes, width: int, height: int) -> bool:
    """Cheaply identify the zero-filled surface returned by failed BitBlt.

    The application layer owns the broader near-black content policy.  This
    narrower native check only decides whether a second Win32 rendering path
    should be attempted, so a legitimate dark game scene remains an ordinary
    captured frame unless every sampled BGR channel is exactly zero.
    """

    pixel_count = width * height
    sample_count = min(pixel_count, _ZERO_FRAME_SAMPLE_LIMIT)
    for sample_index in range(sample_count):
        pixel_index = (sample_index * pixel_count) // sample_count
        offset = pixel_index * PixelFormat.BGRA8.bytes_per_pixel
        if data[offset] or data[offset + 1] or data[offset + 2]:
            return False
    return True


class _TopDownDibReader:
    """Read a DDB into an explicitly top-down, tightly packed BGRA DIB."""

    def __init__(self, get_dibits: Callable[..., int] | None = None) -> None:
        self._get_dibits = get_dibits

    def __call__(
        self,
        device_context: int,
        bitmap_handle: int,
        width: int,
        height: int,
    ) -> bytes:
        stride = width * PixelFormat.BGRA8.bytes_per_pixel
        byte_count = stride * height
        header = _BitmapInfoHeader(
            biSize=ctypes.sizeof(_BitmapInfoHeader),
            biWidth=width,
            # A negative DIB height asks GDI for rows from top to bottom.
            biHeight=-height,
            biPlanes=1,
            biBitCount=32,
            biCompression=_BI_RGB,
            biSizeImage=byte_count,
        )
        pixels = (ctypes.c_ubyte * byte_count)()
        if self._get_dibits is None:
            self._get_dibits = _load_get_dibits()
        get_dibits = self._get_dibits
        copied_rows = int(
            get_dibits(
                device_context,
                bitmap_handle,
                0,
                height,
                pixels,
                ctypes.byref(header),
                _DIB_RGB_COLORS,
            )
        )
        if copied_rows != height:
            get_last_error = getattr(ctypes, "get_last_error", None)
            error_code = int(get_last_error()) if get_last_error is not None else 0
            detail = f" (Windows error {error_code})" if error_code else ""
            raise CaptureError(
                f"번역 대상 화면 픽셀을 읽지 못했습니다: "
                f"{copied_rows}/{height} rows{detail}"
            )
        return bytes(pixels)


class _SelectedBitmap:
    def __init__(self, memory_dc: object, previous_bitmap: object) -> None:
        self._memory_dc = memory_dc
        self._previous_bitmap = previous_bitmap
        self._restored = False

    def restore(self) -> None:
        if self._restored:
            return
        self._memory_dc.SelectObject(self._previous_bitmap)
        self._restored = True


def _delete_bitmap(win32gui: object, bitmap: object) -> None:
    bitmap_handle = int(bitmap.GetHandle())
    if bitmap_handle:
        win32gui.DeleteObject(bitmap_handle)


class WindowsGdiCaptureProvider:
    """Capture the visible client area of an HWND with Win32 GDI.

    The device-dependent compatible bitmap is converted with ``GetDIBits`` and
    a negative DIB height, so every returned frame has top-down BGRA rows.
    """

    def __init__(
        self,
        *,
        win32gui: ModuleType | object | None = None,
        win32ui: ModuleType | object | None = None,
        win32con: ModuleType | object | None = None,
        bitmap_reader: BitmapReader | None = None,
        print_window: PrintWindow | None = None,
        perf_counter_ns: Clock = time.perf_counter_ns,
        capture_error_types: tuple[type[Exception], ...] | None = None,
    ) -> None:
        self._gui = win32gui or importlib.import_module("win32gui")
        self._ui = win32ui or importlib.import_module("win32ui")
        self._con = win32con or importlib.import_module("win32con")
        self._bitmap_reader = bitmap_reader or _TopDownDibReader()
        self._print_window = print_window
        self._perf_counter_ns = perf_counter_ns
        self._capture_error_types = capture_error_types or _default_capture_error_types(
            self._gui,
            self._ui,
            self._con,
        )
        self._render_full_content_targets: set[tuple[int, int]] = set()
        self._native_zero_regions: set[tuple[int, int, int, int, int, int]] = set()
        self._target_lock = Lock()

    def capture_client(self, window: GameWindow) -> CapturedFrame:
        started_ns = self._perf_counter_ns()
        try:
            width, height = self._read_client_size(window.window_id)
            target_key = (window.window_id, window.process_id)
            with self._target_lock:
                prefer_render_full_content = (
                    target_key in self._render_full_content_targets
                )
            fallback_errors = (CaptureError, *self._capture_error_types)
            if prefer_render_full_content:
                try:
                    data = self._capture_pixels(
                        window.window_id,
                        width,
                        height,
                        render_full_content=True,
                    )
                except fallback_errors:
                    with self._target_lock:
                        self._render_full_content_targets.discard(target_key)
                    data = self._capture_pixels(window.window_id, width, height)
                else:
                    if _is_zero_bgr_frame(data, width, height):
                        with self._target_lock:
                            self._render_full_content_targets.discard(target_key)
                        data = self._capture_pixels(window.window_id, width, height)
            else:
                data = self._capture_pixels(window.window_id, width, height)
                if _is_zero_bgr_frame(data, width, height):
                    try:
                        rendered = self._capture_pixels(
                            window.window_id,
                            width,
                            height,
                            render_full_content=True,
                        )
                    except fallback_errors:
                        pass
                    else:
                        if not _is_zero_bgr_frame(rendered, width, height):
                            data = rendered
                            with self._target_lock:
                                self._render_full_content_targets.add(target_key)
            live_width, live_height = self._read_client_size(window.window_id)
            if (live_width, live_height) != (width, height):
                raise CaptureError(
                    "캡처 중 번역 대상 창 Client Area 크기가 변경되어 결과를 폐기했습니다."
                )
        except WindowMinimizedError:
            raise
        except CaptureError:
            raise
        except self._capture_error_types as exc:
            raise CaptureError("번역 대상 창 Client Area 캡처에 실패했습니다.") from exc

        capture_ms = (self._perf_counter_ns() - started_ns) / 1_000_000
        return CapturedFrame(
            width=width,
            height=height,
            stride=width * PixelFormat.BGRA8.bytes_per_pixel,
            data=data,
            capture_ms=capture_ms,
            pixel_format=PixelFormat.BGRA8,
        )

    def capture_region(
        self,
        window: GameWindow,
        region: NormalizedRect,
    ) -> CapturedFrame:
        """Capture only one normalized client ROI when BitBlt supports it.

        Composited targets remembered as PrintWindow-only still use the full
        client fallback, then crop in memory. Ordinary game windows avoid a
        full-frame allocation and transfer on every automatic monitor tick.
        """

        if not isinstance(region, NormalizedRect):
            raise TypeError("region must be NormalizedRect.")
        started_ns = self._perf_counter_ns()
        try:
            width, height = self._read_client_size(window.window_id)
            rect = _normalized_pixel_rect(width, height, region)
            target_key = (window.window_id, window.process_id)
            region_key = (
                window.window_id,
                window.process_id,
                rect.x,
                rect.y,
                rect.width,
                rect.height,
            )
            with self._target_lock:
                render_full_content = target_key in self._render_full_content_targets
                known_native_zero = region_key in self._native_zero_regions
            if render_full_content:
                full = self.capture_client(window)
                data = _crop_bgra_bytes(full, rect)
            else:
                data = self._capture_pixels(
                    window.window_id,
                    rect.width,
                    rect.height,
                    source_x=rect.x,
                    source_y=rect.y,
                )
                region_is_zero = _is_zero_bgr_frame(
                    data,
                    rect.width,
                    rect.height,
                )
                if region_is_zero and not known_native_zero:
                    full = self.capture_client(window)
                    data = _crop_bgra_bytes(full, rect)
                    with self._target_lock:
                        if target_key not in self._render_full_content_targets:
                            self._native_zero_regions.add(region_key)
                elif not region_is_zero and known_native_zero:
                    with self._target_lock:
                        self._native_zero_regions.discard(region_key)
            live_width, live_height = self._read_client_size(window.window_id)
            if (live_width, live_height) != (width, height):
                raise CaptureError(
                    "캡처 중 번역 대상 창 Client Area 크기가 변경되어 결과를 폐기했습니다."
                )
        except WindowMinimizedError:
            raise
        except CaptureError:
            raise
        except self._capture_error_types as exc:
            raise CaptureError(
                "번역 대상 창 Client Area 영역 캡처에 실패했습니다."
            ) from exc

        return CapturedFrame(
            width=rect.width,
            height=rect.height,
            stride=rect.width * PixelFormat.BGRA8.bytes_per_pixel,
            data=data,
            capture_ms=(self._perf_counter_ns() - started_ns) / 1_000_000,
            pixel_format=PixelFormat.BGRA8,
        )

    def _read_client_size(self, window_id: int) -> tuple[int, int]:
        if not self._gui.IsWindow(window_id):
            raise CaptureError("연결된 번역 대상 창이 더 이상 존재하지 않습니다.")
        if self._gui.IsIconic(window_id):
            raise WindowMinimizedError
        left, top, right, bottom = self._gui.GetClientRect(window_id)
        width = int(right - left)
        height = int(bottom - top)
        if width <= 0 or height <= 0:
            raise CaptureError("번역 대상 창 Client Area의 크기가 올바르지 않습니다.")
        return width, height

    def _capture_pixels(
        self,
        window_id: int,
        width: int,
        height: int,
        *,
        render_full_content: bool = False,
        source_x: int = 0,
        source_y: int = 0,
    ) -> bytes:
        client_dc_handle = self._gui.GetDC(window_id)
        if not client_dc_handle:
            raise CaptureError("번역 대상 창의 Client DC를 가져오지 못했습니다.")

        with ExitStack() as resources:
            resources.callback(self._gui.ReleaseDC, window_id, client_dc_handle)

            source_dc = self._ui.CreateDCFromHandle(client_dc_handle)

            memory_dc = source_dc.CreateCompatibleDC()
            resources.callback(memory_dc.DeleteDC)

            bitmap = self._ui.CreateBitmap()
            resources.callback(_delete_bitmap, self._gui, bitmap)
            bitmap.CreateCompatibleBitmap(source_dc, width, height)
            bitmap_handle = int(bitmap.GetHandle())

            previous_bitmap = memory_dc.SelectObject(bitmap)
            selection = _SelectedBitmap(memory_dc, previous_bitmap)
            resources.callback(selection.restore)

            if render_full_content:
                if self._print_window is None:
                    self._print_window = _load_print_window()
                copied = self._print_window(
                    window_id,
                    int(memory_dc.GetSafeHdc()),
                    _PW_CLIENTONLY | _PW_RENDERFULLCONTENT,
                )
                if not copied:
                    raise CaptureError(
                        "번역 대상 창이 전체 화면 렌더링 캡처 요청을 거부했습니다."
                    )
            else:
                copied = memory_dc.BitBlt(
                    (0, 0),
                    (width, height),
                    source_dc,
                    (source_x, source_y),
                    self._con.SRCCOPY,
                )
                if copied is False:
                    raise CaptureError(
                        "번역 대상 화면을 GDI bitmap으로 복사하지 못했습니다."
                    )

            # GetDIBits requires the bitmap not to be selected into a DC.
            selection.restore()
            data = self._bitmap_reader(
                int(source_dc.GetSafeHdc()),
                bitmap_handle,
                width,
                height,
            )

        expected_size = width * height * PixelFormat.BGRA8.bytes_per_pixel
        if len(data) != expected_size:
            raise CaptureError(
                f"캡처된 픽셀 크기가 올바르지 않습니다: "
                f"expected={expected_size}, actual={len(data)}"
            )
        # 32-bit BI_RGB stores BGR plus an undefined high byte. Normalize that
        # byte before exposing the buffer as BGRA8 so Qt and future consumers
        # never interpret driver-specific garbage as transparency.
        opaque_bgra = bytearray(data)
        opaque_bgra[3::4] = b"\xff" * (expected_size // 4)
        return bytes(opaque_bgra)


def _normalized_pixel_rect(
    width: int,
    height: int,
    region: NormalizedRect,
) -> PixelRect:
    left = min(max(math.floor(region.x * width), 0), width - 1)
    top = min(max(math.floor(region.y * height), 0), height - 1)
    right = min(max(math.ceil((region.x + region.width) * width), left + 1), width)
    bottom = min(
        max(math.ceil((region.y + region.height) * height), top + 1),
        height,
    )
    return PixelRect(left, top, right - left, bottom - top)


def _crop_bgra_bytes(frame: CapturedFrame, rect: PixelRect) -> bytes:
    row_bytes = rect.width * PixelFormat.BGRA8.bytes_per_pixel
    rows = []
    for y in range(rect.y, rect.bottom):
        start = (y * frame.stride) + (
            rect.x * PixelFormat.BGRA8.bytes_per_pixel
        )
        rows.append(frame.data[start : start + row_bytes])
    return b"".join(rows)
