from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_SW_SHOWNOACTIVATE = 4
_WDA_EXCLUDEFROMCAPTURE = 0x00000011


class WindowsOverlayStyleAdapter:
    """Apply no-activate/click-through extended styles to an owned Qt window."""

    def __init__(self, user32: object | None = None) -> None:
        if sys.platform != "win32" and user32 is None:
            raise RuntimeError("Windows overlay styles require Windows.")
        if user32 is None:
            native_user32 = ctypes.WinDLL("user32", use_last_error=True)
            native_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            native_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            native_user32.GetForegroundWindow.restype = wintypes.HWND
            native_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
            self._user32 = native_user32
        else:
            self._user32 = user32

    def apply(self, window_id: int, *, click_through: bool) -> None:
        hwnd = _window_id(window_id)
        if not isinstance(click_through, bool):
            raise TypeError("click_through must be a boolean.")
        get_style = self._user32.GetWindowLongPtrW
        set_style = self._user32.SetWindowLongPtrW
        ctypes.set_last_error(0)
        style = int(get_style(wintypes.HWND(hwnd), _GWL_EXSTYLE))
        if style == 0:
            error = ctypes.get_last_error()
            if error:
                raise OSError(error, "GetWindowLongPtrW failed")
        style |= _WS_EX_TOOLWINDOW | _WS_EX_LAYERED | _WS_EX_NOACTIVATE
        if click_through:
            style |= _WS_EX_TRANSPARENT
        else:
            style &= ~_WS_EX_TRANSPARENT
        ctypes.set_last_error(0)
        result = int(set_style(wintypes.HWND(hwnd), _GWL_EXSTYLE, style))
        if result == 0:
            error = ctypes.get_last_error()
            if error:
                raise OSError(error, "SetWindowLongPtrW failed")

    def show_no_activate(self, window_id: int) -> None:
        hwnd = _window_id(window_id)
        if not self._user32.ShowWindow(wintypes.HWND(hwnd), _SW_SHOWNOACTIVATE):
            # ShowWindow returns the previous visibility state, not success.
            return

    def is_foreground(self, window_id: int) -> bool:
        hwnd = _window_id(window_id)
        return int(self._user32.GetForegroundWindow()) == hwnd

    def exclude_from_capture(self, window_id: int) -> None:
        hwnd = _window_id(window_id)
        ctypes.set_last_error(0)
        if not self._user32.SetWindowDisplayAffinity(
            wintypes.HWND(hwnd),
            _WDA_EXCLUDEFROMCAPTURE,
        ):
            error = ctypes.get_last_error()
            raise OSError(error, "SetWindowDisplayAffinity failed")


def _window_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("window_id must be an integer.")
    if value <= 0:
        raise ValueError("window_id must be positive.")
    return value


__all__ = ["WindowsOverlayStyleAdapter"]
