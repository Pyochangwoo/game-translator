import ctypes

from game_translator.infrastructure.native.windows.overlay import (
    WindowsOverlayStyleAdapter,
)


class FakeUser32:
    def __init__(self) -> None:
        self.style = 0
        self.set_styles: list[int] = []
        self.show_calls: list[int] = []
        self.foreground_window = 0
        self.display_affinity_calls: list[int] = []

    def GetWindowLongPtrW(self, _hwnd, _index):
        return self.style

    def SetWindowLongPtrW(self, _hwnd, _index, style):
        previous = self.style
        self.style = int(style)
        self.set_styles.append(self.style)
        return previous or 1

    def ShowWindow(self, _hwnd, command):
        self.show_calls.append(int(command))
        return 1

    def GetForegroundWindow(self):
        return self.foreground_window

    def SetWindowDisplayAffinity(self, _hwnd, affinity):
        self.display_affinity_calls.append(int(affinity))
        return 1


class FailingGetStyleUser32(FakeUser32):
    def GetWindowLongPtrW(self, _hwnd, _index):
        ctypes.set_last_error(1400)
        return 0


def test_windows_overlay_style_toggles_only_click_through_flag() -> None:
    user32 = FakeUser32()
    adapter = WindowsOverlayStyleAdapter(user32)

    adapter.apply(123, click_through=True)
    click_through_style = user32.style
    adapter.apply(123, click_through=False)

    assert click_through_style & 0x20
    assert not user32.style & 0x20
    assert user32.style & 0x08000000
    assert user32.style & 0x00000080
    assert user32.style & 0x00080000


def test_windows_overlay_uses_show_without_activation() -> None:
    user32 = FakeUser32()

    WindowsOverlayStyleAdapter(user32).show_no_activate(123)

    assert user32.show_calls == [4]
    assert ctypes.get_last_error() == 0


def test_windows_overlay_reports_get_style_failure() -> None:
    adapter = WindowsOverlayStyleAdapter(FailingGetStyleUser32())

    try:
        adapter.apply(123, click_through=True)
    except OSError as error:
        assert error.errno == 1400
    else:
        raise AssertionError("GetWindowLongPtrW failure must be reported")


def test_windows_overlay_compares_the_target_foreground_window() -> None:
    user32 = FakeUser32()
    adapter = WindowsOverlayStyleAdapter(user32)
    user32.foreground_window = 123

    assert adapter.is_foreground(123) is True
    assert adapter.is_foreground(456) is False


def test_windows_overlay_excludes_inplace_surface_from_capture() -> None:
    user32 = FakeUser32()
    adapter = WindowsOverlayStyleAdapter(user32)

    adapter.exclude_from_capture(123)

    assert user32.display_affinity_calls == [0x00000011]
