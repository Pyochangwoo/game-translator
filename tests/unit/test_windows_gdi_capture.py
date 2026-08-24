from __future__ import annotations

import ctypes
from dataclasses import dataclass

import pytest

from game_translator.domain.errors import CapabilityUnavailable, CaptureError, WindowMinimizedError
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    GameWindow,
    NormalizedRect,
    PixelFormat,
)
from game_translator.infrastructure.capture import UnavailableCaptureProvider
from game_translator.infrastructure.capture.windows_gdi import (
    WindowsGdiCaptureProvider,
    _BitmapInfoHeader,
    _TopDownDibReader,
)
from game_translator.infrastructure.native import capabilities as capabilities_module
from game_translator.infrastructure.native import factory
from game_translator.infrastructure.native.capabilities import SystemNativeCapabilities


class NativeCaptureError(Exception):
    pass


@dataclass
class FakeBitmap:
    events: list[object]
    failure_stage: str | None = None
    created: bool = False

    def CreateCompatibleBitmap(self, source_dc: object, width: int, height: int) -> None:
        self.events.append(("create_bitmap", source_dc, width, height))
        if self.failure_stage == "create_bitmap":
            raise NativeCaptureError("bitmap failed")
        self.created = True

    def GetHandle(self) -> int:
        self.events.append("bitmap_handle")
        return 44 if self.created else 0


class FakeMemoryDc:
    def __init__(self, events: list[object], failure_stage: str | None = None) -> None:
        self.events = events
        self.failure_stage = failure_stage
        self.previous_bitmap = object()

    def SelectObject(self, selected: object) -> object:
        self.events.append(("select", selected))
        return self.previous_bitmap

    def BitBlt(
        self,
        destination: tuple[int, int],
        size: tuple[int, int],
        source_dc: object,
        source: tuple[int, int],
        operation: int,
    ) -> None:
        self.events.append(("bitblt", destination, size, source_dc, source, operation))
        if self.failure_stage == "bitblt":
            raise NativeCaptureError("copy failed")

    def DeleteDC(self) -> None:
        self.events.append("delete_memory_dc")

    def GetSafeHdc(self) -> int:
        self.events.append("memory_hdc")
        return 55


class FakeSourceDc:
    def __init__(self, events: list[object], failure_stage: str | None = None) -> None:
        self.events = events
        self.failure_stage = failure_stage
        self.memory_dc = FakeMemoryDc(events, failure_stage)

    def CreateCompatibleDC(self) -> FakeMemoryDc:
        self.events.append("create_memory_dc")
        if self.failure_stage == "create_memory_dc":
            raise NativeCaptureError("memory DC failed")
        return self.memory_dc

    def GetSafeHdc(self) -> int:
        self.events.append("source_hdc")
        return 33

    def DeleteDC(self) -> None:
        self.events.append("delete_source_dc")


class FakeWin32Ui:
    def __init__(self, events: list[object], failure_stage: str | None = None) -> None:
        self.events = events
        self.failure_stage = failure_stage
        self.source_dc = FakeSourceDc(events, failure_stage)
        self.bitmap = FakeBitmap(events, failure_stage)

    def CreateDCFromHandle(self, client_dc: int) -> FakeSourceDc:
        self.events.append(("create_source_dc", client_dc))
        if self.failure_stage == "create_source_dc":
            raise NativeCaptureError("source DC failed")
        return self.source_dc

    def CreateBitmap(self) -> FakeBitmap:
        self.events.append("create_bitmap_object")
        return self.bitmap


class FakeWin32Gui:
    def __init__(
        self,
        events: list[object],
        *,
        minimized: bool = False,
        valid: bool = True,
    ) -> None:
        self.events = events
        self.minimized = minimized
        self.valid = valid

    def IsWindow(self, window_id: int) -> bool:
        self.events.append(("is_window", window_id))
        return self.valid

    def IsIconic(self, window_id: int) -> bool:
        self.events.append(("is_iconic", window_id))
        return self.minimized

    def GetClientRect(self, window_id: int) -> tuple[int, int, int, int]:
        self.events.append(("client_rect", window_id))
        return (0, 0, 2, 2)

    def GetDC(self, window_id: int) -> int:
        self.events.append(("get_dc", window_id))
        return 22

    def DeleteObject(self, bitmap_handle: int) -> None:
        self.events.append(("delete_bitmap", bitmap_handle))

    def ReleaseDC(self, window_id: int, client_dc: int) -> None:
        self.events.append(("release_dc", window_id, client_dc))


class FakeWin32Con:
    SRCCOPY = 0x00CC0020


def _window() -> GameWindow:
    return GameWindow(
        window_id=101,
        process_id=201,
        process_name="game.exe",
        window_class="GameWindow",
        title="Game",
        client_x=10,
        client_y=20,
        client_width=2,
        client_height=2,
        minimized=False,
    )


def _capabilities(capture: Availability) -> CapabilityReport:
    available = Availability(CapabilityState.AVAILABLE)
    return CapabilityReport(
        window_detection=available,
        capture=capture,
        global_hotkeys=available,
        system_tray=available,
    )


def _provider(
    events: list[object],
    *,
    bitmap_reader=None,
    failure_stage: str | None = None,
    minimized: bool = False,
    valid: bool = True,
    clock=None,
) -> WindowsGdiCaptureProvider:
    return WindowsGdiCaptureProvider(
        win32gui=FakeWin32Gui(events, minimized=minimized, valid=valid),
        win32ui=FakeWin32Ui(events, failure_stage),
        win32con=FakeWin32Con(),
        bitmap_reader=bitmap_reader or (lambda *_args: bytes(16)),
        perf_counter_ns=clock or iter((0, 1_000_000)).__next__,
        capture_error_types=(NativeCaptureError,),
    )


def test_capture_preserves_top_down_bgra_and_releases_every_gdi_resource() -> None:
    events: list[object] = []
    # The high byte of 32-bit BI_RGB is undefined and must become opaque alpha.
    pixels = bytes((0, 0, 255, 0) * 2 + (255, 0, 0, 17) * 2)

    def read_bitmap(hdc: int, bitmap: int, width: int, height: int) -> bytes:
        events.append(("read_bitmap", hdc, bitmap, width, height))
        return pixels

    provider = _provider(
        events,
        bitmap_reader=read_bitmap,
        clock=iter((1_000_000, 5_250_000)).__next__,
    )

    frame = provider.capture_client(_window())

    assert frame.pixel_format is PixelFormat.BGRA8
    assert (frame.width, frame.height, frame.stride) == (2, 2, 8)
    assert frame.data[:8] == bytes((0, 0, 255, 255) * 2)
    assert frame.data[8:] == bytes((255, 0, 0, 255) * 2)
    assert frame.capture_ms == 4.25
    assert ("read_bitmap", 33, 44, 2, 2) in events
    cleanup_start = events.index(("delete_bitmap", 44))
    assert events[cleanup_start : cleanup_start + 3] == [
        ("delete_bitmap", 44),
        "delete_memory_dc",
        ("release_dc", 101, 22),
    ]
    assert "delete_source_dc" not in events


def test_region_capture_bitblts_only_the_requested_client_roi() -> None:
    events: list[object] = []

    def read_bitmap(_hdc: int, _bitmap: int, width: int, height: int) -> bytes:
        return bytes((10, 20, 30, 0)) * (width * height)

    provider = _provider(
        events,
        bitmap_reader=read_bitmap,
        clock=iter((0, 2_000_000)).__next__,
    )

    frame = provider.capture_region(
        _window(),
        NormalizedRect(0.5, 0, 0.5, 1),
    )

    assert (frame.width, frame.height, frame.stride) == (1, 2, 4)
    assert frame.data == bytes((10, 20, 30, 255)) * 2
    assert (
        "bitblt",
        (0, 0),
        (1, 2),
        provider._ui.source_dc,
        (1, 0),
        FakeWin32Con.SRCCOPY,
    ) in events


def test_win32ui_specific_errors_are_wrapped_at_the_native_boundary() -> None:
    events: list[object] = []
    ui = FakeWin32Ui(events, failure_stage="bitblt")
    ui.error = NativeCaptureError
    provider = WindowsGdiCaptureProvider(
        win32gui=FakeWin32Gui(events),
        win32ui=ui,
        win32con=FakeWin32Con(),
        bitmap_reader=lambda *_args: bytes(16),
        perf_counter_ns=iter((0, 1_000_000)).__next__,
    )

    with pytest.raises(CaptureError, match="Client Area 캡처에 실패") as error:
        provider.capture_client(_window())

    assert isinstance(error.value.__cause__, NativeCaptureError)


def test_zero_filled_bitblt_retries_with_full_content_and_remembers_target() -> None:
    events: list[object] = []
    zero = bytes(16)
    visible = bytes((10, 20, 30, 0) * 4)
    payloads = iter((zero, visible, visible))
    print_calls: list[tuple[int, int, int]] = []
    ticks = iter((0, 4_000_000, 10_000_000, 13_000_000))
    provider = WindowsGdiCaptureProvider(
        win32gui=FakeWin32Gui(events),
        win32ui=FakeWin32Ui(events),
        win32con=FakeWin32Con(),
        bitmap_reader=lambda *_args: next(payloads),
        print_window=lambda *args: print_calls.append(args) or 1,
        perf_counter_ns=ticks.__next__,
        capture_error_types=(NativeCaptureError,),
    )

    first = provider.capture_client(_window())
    bitblt_count_after_first = sum(
        isinstance(event, tuple) and event[0] == "bitblt" for event in events
    )
    second = provider.capture_client(_window())

    assert first.data == bytes((10, 20, 30, 255) * 4)
    assert second.data == first.data
    assert first.capture_ms == 4.0
    assert second.capture_ms == 3.0
    assert bitblt_count_after_first == 1
    assert sum(
        isinstance(event, tuple) and event[0] == "bitblt" for event in events
    ) == 1
    assert print_calls == [(101, 55, 3), (101, 55, 3)]


def test_full_content_zero_result_remains_black_and_is_not_preferred() -> None:
    events: list[object] = []
    payloads = iter((bytes(16), bytes(16), bytes((1, 2, 3, 0) * 4)))
    print_calls: list[tuple[int, int, int]] = []
    provider = WindowsGdiCaptureProvider(
        win32gui=FakeWin32Gui(events),
        win32ui=FakeWin32Ui(events),
        win32con=FakeWin32Con(),
        bitmap_reader=lambda *_args: next(payloads),
        print_window=lambda *args: print_calls.append(args) or 1,
        perf_counter_ns=iter((0, 1_000_000, 2_000_000, 3_000_000)).__next__,
        capture_error_types=(NativeCaptureError,),
    )

    first = provider.capture_client(_window())
    second = provider.capture_client(_window())

    assert first.data == bytes((0, 0, 0, 255) * 4)
    assert second.data == bytes((1, 2, 3, 255) * 4)
    assert len(print_calls) == 1
    assert sum(
        isinstance(event, tuple) and event[0] == "bitblt" for event in events
    ) == 2


def test_capture_is_discarded_when_client_resizes_during_bitmap_read() -> None:
    events: list[object] = []
    gui = FakeWin32Gui(events)
    client_rects = iter(((0, 0, 2, 2), (0, 0, 1, 2)))
    gui.GetClientRect = lambda _window_id: next(client_rects)
    provider = WindowsGdiCaptureProvider(
        win32gui=gui,
        win32ui=FakeWin32Ui(events),
        win32con=FakeWin32Con(),
        bitmap_reader=lambda *_args: bytes(16),
        perf_counter_ns=iter((0, 1_000_000)).__next__,
        capture_error_types=(NativeCaptureError,),
    )

    with pytest.raises(CaptureError, match="크기가 변경"):
        provider.capture_client(_window())


def test_capture_is_discarded_when_window_minimizes_during_bitmap_read() -> None:
    events: list[object] = []
    gui = FakeWin32Gui(events)
    minimized_states = iter((False, True))
    gui.IsIconic = lambda _window_id: next(minimized_states)
    provider = WindowsGdiCaptureProvider(
        win32gui=gui,
        win32ui=FakeWin32Ui(events),
        win32con=FakeWin32Con(),
        bitmap_reader=lambda *_args: bytes(16),
        perf_counter_ns=iter((0, 1_000_000)).__next__,
        capture_error_types=(NativeCaptureError,),
    )

    with pytest.raises(WindowMinimizedError):
        provider.capture_client(_window())


@pytest.mark.parametrize(
    ("failure_stage", "expected_cleanup"),
    [
        ("create_source_dc", [("release_dc", 101, 22)]),
        ("create_memory_dc", [("release_dc", 101, 22)]),
        (
            "create_bitmap",
            ["delete_memory_dc", ("release_dc", 101, 22)],
        ),
        (
            "bitblt",
            [
                ("delete_bitmap", 44),
                "delete_memory_dc",
                ("release_dc", 101, 22),
            ],
        ),
    ],
)
def test_native_failure_releases_every_resource_created_so_far(
    failure_stage: str,
    expected_cleanup: list[object],
) -> None:
    events: list[object] = []
    provider = _provider(events, failure_stage=failure_stage)

    with pytest.raises(CaptureError, match="Client Area 캡처에 실패") as error:
        provider.capture_client(_window())

    assert isinstance(error.value.__cause__, NativeCaptureError)
    assert events[-len(expected_cleanup) :] == expected_cleanup
    assert "delete_source_dc" not in events


def test_bitmap_reader_failure_still_releases_every_resource() -> None:
    events: list[object] = []

    def fail_reader(*_args: object) -> bytes:
        raise NativeCaptureError("pixel read failed")

    provider = _provider(events, bitmap_reader=fail_reader)

    with pytest.raises(CaptureError, match="Client Area 캡처에 실패"):
        provider.capture_client(_window())

    assert events[-3:] == [
        ("delete_bitmap", 44),
        "delete_memory_dc",
        ("release_dc", 101, 22),
    ]
    assert "delete_source_dc" not in events


def test_minimized_or_vanished_window_is_rejected_before_allocating_a_dc() -> None:
    minimized_events: list[object] = []
    with pytest.raises(WindowMinimizedError):
        _provider(minimized_events, minimized=True).capture_client(_window())
    assert not any(isinstance(event, tuple) and event[0] == "get_dc" for event in minimized_events)

    vanished_events: list[object] = []
    with pytest.raises(CaptureError, match="더 이상 존재하지 않습니다"):
        _provider(vanished_events, valid=False).capture_client(_window())
    assert vanished_events == [("is_window", 101)]


def test_mismatched_bitmap_size_is_rejected_after_resource_cleanup() -> None:
    events: list[object] = []
    provider = _provider(events, bitmap_reader=lambda *_args: bytes(15))

    with pytest.raises(CaptureError, match="픽셀 크기가 올바르지 않습니다"):
        provider.capture_client(_window())

    assert events[-3:] == [
        ("delete_bitmap", 44),
        "delete_memory_dc",
        ("release_dc", 101, 22),
    ]
    assert "delete_source_dc" not in events


def test_dib_reader_requests_top_down_bgra_rows() -> None:
    expected = bytes(range(16))
    observed: dict[str, int] = {}

    def get_dibits(
        hdc: int,
        bitmap: int,
        first_row: int,
        row_count: int,
        pixels: object,
        header_pointer: object,
        color_mode: int,
    ) -> int:
        header = ctypes.cast(
            header_pointer,
            ctypes.POINTER(_BitmapInfoHeader),
        ).contents
        observed.update(
            hdc=hdc,
            bitmap=bitmap,
            first_row=first_row,
            row_count=row_count,
            width=header.biWidth,
            height=header.biHeight,
            bit_count=header.biBitCount,
            color_mode=color_mode,
        )
        ctypes.memmove(pixels, expected, len(expected))
        return row_count

    data = _TopDownDibReader(get_dibits)(33, 44, 2, 2)

    assert data == expected
    assert observed == {
        "hdc": 33,
        "bitmap": 44,
        "first_row": 0,
        "row_count": 2,
        "width": 2,
        "height": -2,
        "bit_count": 32,
        "color_mode": 0,
    }


def test_dib_reader_rejects_partial_scanline_copy() -> None:
    reader = _TopDownDibReader(lambda *_args: 1)

    with pytest.raises(CaptureError, match="1/2 rows"):
        reader(33, 44, 2, 2)


def test_capture_factory_selects_windows_provider_when_capability_is_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = object()
    monkeypatch.setattr(factory.sys, "platform", "win32")
    monkeypatch.setattr(factory, "WindowsGdiCaptureProvider", lambda: sentinel)

    provider = factory.create_capture_provider(
        _capabilities(Availability(CapabilityState.AVAILABLE))
    )

    assert provider is sentinel


def test_capture_factory_preserves_unavailable_capability_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(factory.sys, "platform", "win32")
    provider = factory.create_capture_provider(
        _capabilities(
            Availability(CapabilityState.UNAVAILABLE, "pywin32가 설치되지 않았습니다.")
        )
    )

    assert isinstance(provider, UnavailableCaptureProvider)
    with pytest.raises(CapabilityUnavailable, match="pywin32가 설치되지 않았습니다"):
        provider.capture_client(_window())


def test_capture_factory_falls_back_when_native_adapter_initialization_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(factory.sys, "platform", "win32")

    def fail_provider() -> object:
        raise OSError("broken native DLL")

    monkeypatch.setattr(factory, "WindowsGdiCaptureProvider", fail_provider)

    provider = factory.create_capture_provider(
        _capabilities(Availability(CapabilityState.AVAILABLE))
    )

    assert isinstance(provider, UnavailableCaptureProvider)
    with pytest.raises(CapabilityUnavailable, match="OSError"):
        provider.capture_client(_window())


def test_native_capability_reports_missing_capture_module_separately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capabilities_module.sys, "platform", "win32")
    monkeypatch.setattr(
        capabilities_module.importlib.util,
        "find_spec",
        lambda module_name: None if module_name == "win32ui" else object(),
    )

    report = SystemNativeCapabilities().inspect()

    assert report.window_detection.available
    assert not report.capture.available
    assert "win32ui" in report.capture.reason


def test_native_capability_reports_module_initialization_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(capabilities_module.sys, "platform", "win32")
    monkeypatch.setattr(
        capabilities_module.importlib.util,
        "find_spec",
        lambda _module_name: object(),
    )

    def import_module(module_name: str) -> object:
        if module_name == "win32ui":
            raise OSError("DLL load failed")
        return object()

    monkeypatch.setattr(
        capabilities_module.importlib,
        "import_module",
        import_module,
    )

    report = SystemNativeCapabilities().inspect()

    assert report.window_detection.available
    assert not report.capture.available
    assert "win32ui" in report.capture.reason
    assert "OSError" in report.capture.reason
