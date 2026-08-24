import os

from game_translator.infrastructure.native.windows.window_catalog import WindowsWindowCatalog


class FakeWin32Gui:
    def EnumWindows(self, callback, extra):
        for window_id in (10, 20, 30, 40, 50):
            callback(window_id, extra)

    def IsWindowVisible(self, window_id):
        return window_id != 20

    def GetWindowText(self, window_id):
        return "Game" if window_id != 30 else ""

    def GetClientRect(self, window_id):
        return (0, 0, 1280, 720) if window_id != 40 else (0, 0, 0, 0)

    def ClientToScreen(self, _window_id, _point):
        return (120, 80)

    def GetClassName(self, _window_id):
        return "GameClass"

    def IsIconic(self, _window_id):
        return True


class FakeWin32Process:
    def GetWindowThreadProcessId(self, window_id):
        if window_id == 50:
            return (1, os.getpid())
        return (1, window_id + 1000)


class VanishedWindowError(Exception):
    pass


def test_catalog_filters_non_game_windows_and_converts_client_coordinates() -> None:
    dpi_window_ids: list[int] = []

    def resolve_dpi(window_id: int) -> int:
        dpi_window_ids.append(window_id)
        return 144

    catalog = WindowsWindowCatalog(
        win32gui=FakeWin32Gui(),
        win32process=FakeWin32Process(),
        process_name_resolver=lambda process_id: f"process-{process_id}.exe",
        dpi_resolver=resolve_dpi,
    )
    windows = catalog.list_visible()
    assert len(windows) == 1
    window = windows[0]
    assert window.window_id == 10
    assert window.process_id == 1010
    assert window.process_name == "process-1010.exe"
    assert window.window_class == "GameClass"
    assert window.title == "Game"
    assert (window.client_x, window.client_y) == (120, 80)
    assert (window.client_width, window.client_height) == (1280, 720)
    assert window.minimized
    assert window.dpi == 144
    assert dpi_window_ids == [10]


def test_catalog_skips_vanished_windows_and_candidates_without_process_identity() -> None:
    class RacingWin32Gui(FakeWin32Gui):
        def EnumWindows(self, callback, extra):
            for window_id in (60, 70, 10):
                callback(window_id, extra)

        def GetWindowText(self, window_id):
            if window_id == 60:
                raise VanishedWindowError("invalid HWND")
            return super().GetWindowText(window_id)

    catalog = WindowsWindowCatalog(
        win32gui=RacingWin32Gui(),
        win32process=FakeWin32Process(),
        process_name_resolver=lambda process_id: "" if process_id == 1070 else "game.exe",
        dpi_resolver=lambda _window_id: 96,
        window_error_types=(OSError, RuntimeError, VanishedWindowError),
    )

    windows = catalog.list_visible()

    assert tuple(window.window_id for window in windows) == (10,)
