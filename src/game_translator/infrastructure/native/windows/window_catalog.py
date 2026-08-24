from __future__ import annotations

import ctypes
import importlib
import os
from collections.abc import Callable, Sequence
from ctypes import wintypes
from types import ModuleType

from game_translator.domain.models import GameWindow

ProcessNameResolver = Callable[[int], str]
DpiResolver = Callable[[int], int]


def _default_window_error_types() -> tuple[type[Exception], ...]:
    try:
        pywintypes = importlib.import_module("pywintypes")
    except ImportError:
        return (OSError, RuntimeError)
    return (OSError, RuntimeError, pywintypes.error)


def _default_process_name_resolver(process_id: int) -> str:
    psutil = importlib.import_module("psutil")
    try:
        return str(psutil.Process(process_id).name())
    except (psutil.Error, OSError):
        return ""


def _default_dpi_resolver(window_id: int) -> int:
    try:
        get_dpi_for_window = ctypes.windll.user32.GetDpiForWindow
        get_dpi_for_window.argtypes = (wintypes.HWND,)
        get_dpi_for_window.restype = wintypes.UINT
        dpi = int(get_dpi_for_window(window_id))
    except (AttributeError, OSError, TypeError, ValueError):
        return 96
    return dpi if dpi > 0 else 96


class WindowsWindowCatalog:
    """Read-only Win32 top-level window enumeration adapter."""

    def __init__(
        self,
        *,
        win32gui: ModuleType | object | None = None,
        win32process: ModuleType | object | None = None,
        process_name_resolver: ProcessNameResolver = _default_process_name_resolver,
        dpi_resolver: DpiResolver = _default_dpi_resolver,
        window_error_types: tuple[type[Exception], ...] | None = None,
    ) -> None:
        self._gui = win32gui or importlib.import_module("win32gui")
        self._process = win32process or importlib.import_module("win32process")
        self._process_name_resolver = process_name_resolver
        self._dpi_resolver = dpi_resolver
        self._window_error_types = window_error_types or _default_window_error_types()

    def list_visible(self) -> Sequence[GameWindow]:
        windows: list[GameWindow] = []

        def visit(window_id: int, _extra: object) -> bool:
            try:
                if not self._gui.IsWindowVisible(window_id):
                    return True
                title = str(self._gui.GetWindowText(window_id)).strip()
                if not title:
                    return True
                left, top, right, bottom = self._gui.GetClientRect(window_id)
                width = int(right - left)
                height = int(bottom - top)
                if width <= 0 or height <= 0:
                    return True
                client_x, client_y = self._gui.ClientToScreen(window_id, (0, 0))
                _thread_id, process_id = self._process.GetWindowThreadProcessId(window_id)
                if int(process_id) == os.getpid():
                    return True
                process_name = self._process_name_resolver(int(process_id)).strip()
                window_class = str(self._gui.GetClassName(window_id)).strip()
                if not process_name or not window_class:
                    return True
                windows.append(
                    GameWindow(
                        window_id=int(window_id),
                        process_id=int(process_id),
                        process_name=process_name,
                        window_class=window_class,
                        title=title,
                        client_x=int(client_x),
                        client_y=int(client_y),
                        client_width=width,
                        client_height=height,
                        minimized=bool(self._gui.IsIconic(window_id)),
                        dpi=self._dpi_resolver(int(window_id)),
                    )
                )
            except self._window_error_types:
                return True
            return True

        self._gui.EnumWindows(visit, None)
        return tuple(
            sorted(
                windows,
                key=lambda item: (
                    item.process_name.casefold(),
                    item.title.casefold(),
                    item.window_id,
                ),
            )
        )
