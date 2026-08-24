from __future__ import annotations

from dataclasses import dataclass
from threading import Lock

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from game_translator.application.region_selector import (
    RegionSelectorAction,
    RegionSelectorSnapshot,
    ShortcutHelpEntry,
)
from game_translator.application.selector_input import (
    RegionSelectorInput,
    RegionSelectorInputSource,
)
from game_translator.presentation.qt.translation_overlay import (
    OverlayWindowStyleAdapter,
)


class RegionSelectorOverlay(QWidget):
    region_selected = Signal(str)
    action_requested = Signal(str)
    dismissed = Signal()

    def __init__(
        self,
        style_adapter: OverlayWindowStyleAdapter | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._style_adapter = style_adapter
        self._snapshot: RegionSelectorSnapshot | None = None
        self.setObjectName("regionSelectorOverlay")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(
            "#regionSelectorOverlay { background: #0f172a; color: #f8fafc; "
            "border: 1px solid #64748b; border-radius: 10px; }"
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 12, 12, 12)
        self._layout.setSpacing(5)

    @property
    def snapshot(self) -> RegionSelectorSnapshot | None:
        return self._snapshot

    def show_snapshot(
        self,
        snapshot: RegionSelectorSnapshot,
        shortcut_entries: tuple[ShortcutHelpEntry, ...] = (),
    ) -> None:
        if not isinstance(snapshot, RegionSelectorSnapshot):
            raise TypeError("snapshot must be RegionSelectorSnapshot.")
        _validate_shortcut_entries(shortcut_entries)
        self._snapshot = snapshot
        self._clear_layout()
        title = QLabel("번역할 영역 선택", self)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self._layout.addWidget(title)
        for entry in snapshot.entries:
            suffix = " · 기본" if entry.is_default else ""
            label = QLabel(
                f"{entry.number}  {entry.region.name}{suffix}",
                self,
            )
            label.setTextFormat(Qt.TextFormat.PlainText)
            self._layout.addWidget(label)
        if shortcut_entries:
            shortcut_title = QLabel("현재 단축키", self)
            shortcut_title.setTextFormat(Qt.TextFormat.PlainText)
            shortcut_title.setStyleSheet("font-weight: 700; margin-top: 5px;")
            self._layout.addWidget(shortcut_title)
            for entry in shortcut_entries:
                shortcut = QLabel(f"{entry.chord}  ·  {entry.label}", self)
                shortcut.setTextFormat(Qt.TextFormat.PlainText)
                shortcut.setWordWrap(True)
                self._layout.addWidget(shortcut)
        hint = QLabel(
            "1~9: 한 영역 · Shift: 기본 · Ctrl: 기본+추가 · Esc: 닫기",
            self,
        )
        hint.setTextFormat(Qt.TextFormat.PlainText)
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #cbd5e1;")
        self._layout.addWidget(hint)
        self.adjustSize()
        self._show_no_activate()

    def choose_number(self, number: int) -> bool:
        """Consume one open snapshot selection, including native key routes."""

        snapshot = self._snapshot
        if snapshot is None:
            return False
        region = snapshot.select(number)
        if region is None:
            return False
        self._close_surface()
        self.region_selected.emit(region.id)
        self.dismissed.emit()
        return True

    def request_quick_action(self, action: RegionSelectorAction) -> bool:
        """Consume one open snapshot quick action without taking focus."""

        if not isinstance(action, RegionSelectorAction):
            raise TypeError("action must be RegionSelectorAction.")
        if self._snapshot is None:
            return False
        self._close_surface()
        self.action_requested.emit(action.value)
        self.dismissed.emit()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._dismiss()
            return
        if event.key() == Qt.Key.Key_Shift:
            self.request_quick_action(RegionSelectorAction.TRANSLATE_DEFAULT)
            return
        if event.key() == Qt.Key.Key_Control:
            self.request_quick_action(
                RegionSelectorAction.TRANSLATE_DEFAULT_AND_ADDITIONAL
            )
            return
        number = _number_key(event.key())
        if (
            number is not None
            and self._snapshot is not None
            and self.choose_number(number)
        ):
            return
        super().keyPressEvent(event)

    def _close_surface(self) -> bool:
        was_open = self._snapshot is not None
        self._snapshot = None
        self.hide()
        return was_open

    def _dismiss(self) -> None:
        was_open = self._close_surface()
        if was_open:
            self.dismissed.emit()

    def dismiss(self) -> None:
        self._dismiss()

    def _clear_layout(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _show_no_activate(self) -> None:
        window_id = int(self.winId())
        if self._style_adapter is not None:
            self._style_adapter.apply(window_id, click_through=True)
        self.show()
        if self._style_adapter is not None:
            self._style_adapter.show_no_activate(window_id)


class ShortcutHelpOverlay(QWidget):
    def __init__(
        self,
        style_adapter: OverlayWindowStyleAdapter | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._style_adapter = style_adapter
        self.setObjectName("shortcutHelpOverlay")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setStyleSheet(
            "#shortcutHelpOverlay { background: #111827; color: #f9fafb; "
            "border: 1px solid #6b7280; border-radius: 10px; }"
        )
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 12, 12, 12)

    def show_entries(self, entries: tuple[ShortcutHelpEntry, ...]) -> None:
        _validate_shortcut_entries(entries)
        self._clear_layout()
        title = QLabel("단축키 도움말", self)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self._layout.addWidget(title)
        for entry in entries:
            label = QLabel(f"{entry.chord}  ·  {entry.label}", self)
            label.setTextFormat(Qt.TextFormat.PlainText)
            self._layout.addWidget(label)
        self.adjustSize()
        self._show_no_activate()

    def _clear_layout(self) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _show_no_activate(self) -> None:
        window_id = int(self.winId())
        if self._style_adapter is not None:
            self._style_adapter.apply(window_id, click_through=True)
        self.show()
        if self._style_adapter is not None:
            self._style_adapter.show_no_activate(window_id)


class RegionSelectorInputController(QObject):
    """Move native worker callbacks onto Qt before touching selector widgets."""

    _input_received = Signal(object)

    def __init__(
        self,
        overlay: RegionSelectorOverlay,
        input_source: RegionSelectorInputSource,
        parent: QObject | None = None,
    ) -> None:
        if not isinstance(overlay, RegionSelectorOverlay):
            raise TypeError("overlay must be RegionSelectorOverlay.")
        super().__init__(parent)
        self._overlay = overlay
        self._input_source = input_source
        self._closed = False
        self._activation_generation = 0
        self._active_generation: int | None = None
        self._source_close_lock = Lock()
        self._source_closed = False
        self._input_received.connect(
            self._dispatch,
            Qt.ConnectionType.QueuedConnection,
        )
        self._overlay.dismissed.connect(self._overlay_dismissed)

    def show(
        self,
        snapshot: RegionSelectorSnapshot,
        shortcut_entries: tuple[ShortcutHelpEntry, ...],
    ) -> None:
        if self._closed:
            raise RuntimeError("The Region selector input controller is closed.")
        self._invalidate_activation()
        try:
            self._overlay.show_snapshot(snapshot, shortcut_entries)
            self._activation_generation += 1
            generation = self._activation_generation
            self._active_generation = generation
            self._input_source.activate(
                lambda selector_input: self._input_received.emit(
                    _QueuedSelectorInput(generation, selector_input)
                )
            )
        except Exception:
            self._overlay.dismiss()
            raise

    def detach(self) -> None:
        """Detach Qt state without waiting for the native input worker to close."""

        if self._closed:
            return
        self._closed = True
        self._invalidate_activation()
        self._overlay.dismiss()

    def close_input_source(self) -> None:
        """Close the native source; callers may run this on a bounded worker."""

        with self._source_close_lock:
            if self._source_closed:
                return
            self._input_source.close()
            self._source_closed = True

    def close(self) -> None:
        """Synchronous convenience close for non-runtime owners and tests."""

        self.detach()
        self.close_input_source()

    @Slot()
    def _overlay_dismissed(self) -> None:
        self._invalidate_activation()

    def _invalidate_activation(self) -> None:
        self._active_generation = None
        self._activation_generation += 1
        self._input_source.deactivate()

    @Slot(object)
    def _dispatch(self, queued_input: object) -> None:
        if (
            self._closed
            or not isinstance(queued_input, _QueuedSelectorInput)
            or queued_input.generation != self._active_generation
        ):
            return
        selector_input = queued_input.selector_input
        number = selector_input.number
        if number is not None:
            self._overlay.choose_number(number)
            return
        if selector_input is RegionSelectorInput.SHIFT:
            self._overlay.request_quick_action(
                RegionSelectorAction.TRANSLATE_DEFAULT
            )
            return
        if selector_input is RegionSelectorInput.CONTROL:
            self._overlay.request_quick_action(
                RegionSelectorAction.TRANSLATE_DEFAULT_AND_ADDITIONAL
            )
            return
        if selector_input is RegionSelectorInput.ESCAPE:
            self._overlay.dismiss()


@dataclass(frozen=True, slots=True)
class _QueuedSelectorInput:
    generation: int
    selector_input: RegionSelectorInput

    def __post_init__(self) -> None:
        if isinstance(self.generation, bool) or not isinstance(self.generation, int):
            raise TypeError("generation must be an integer.")
        if self.generation <= 0:
            raise ValueError("generation must be positive.")
        if not isinstance(self.selector_input, RegionSelectorInput):
            raise TypeError("selector_input must be RegionSelectorInput.")


def _number_key(key: int) -> int | None:
    if Qt.Key.Key_1 <= key <= Qt.Key.Key_9:
        return key - Qt.Key.Key_0
    return None


def _validate_shortcut_entries(entries: object) -> None:
    if not isinstance(entries, tuple) or any(
        not isinstance(entry, ShortcutHelpEntry) for entry in entries
    ):
        raise TypeError("entries must contain ShortcutHelpEntry values.")


__all__ = [
    "RegionSelectorInputController",
    "RegionSelectorOverlay",
    "ShortcutHelpOverlay",
]
