from __future__ import annotations

from collections.abc import Callable

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QStyle, QSystemTrayIcon

from game_translator.presentation.qt.main_window import MainWindow


class TrayController:
    def __init__(
        self,
        app: QApplication,
        window: MainWindow,
        exit_callback: Callable[[], None],
    ) -> None:
        self._app = app
        self._window = window
        self._exit_callback = exit_callback
        self._tray: QSystemTrayIcon | None = None
        self._menu: QMenu | None = None

    @property
    def available(self) -> bool:
        return self._tray is not None

    def start(self) -> bool:
        if self._tray is not None:
            return True
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        tray = QSystemTrayIcon(self._window)
        tray.setToolTip("Game Translator")
        tray.setIcon(self._app.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))
        menu = QMenu(self._window)
        open_action = QAction("열기", menu)
        open_action.triggered.connect(self._show_window)
        exit_action = QAction("종료", menu)
        exit_action.triggered.connect(self._exit_callback)
        menu.addAction(open_action)
        menu.addSeparator()
        menu.addAction(exit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(lambda _reason: self._show_window())
        tray.show()
        self._menu = menu
        self._tray = tray
        return True

    def stop(self) -> None:
        if self._tray is not None:
            self._tray.hide()
            self._tray.deleteLater()
            self._tray = None
        if self._menu is not None:
            self._menu.deleteLater()
            self._menu = None

    def _show_window(self) -> None:
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()
