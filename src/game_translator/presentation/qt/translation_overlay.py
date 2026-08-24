from __future__ import annotations

import math
from dataclasses import replace
from functools import partial
from typing import Protocol

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QCheckBox, QFrame, QLabel, QVBoxLayout, QWidget

from game_translator.application.overlay import OverlayView, overlay_screen_rect
from game_translator.domain.models import GameWindow, NormalizedRect
from game_translator.domain.overlay import OverlayMode

_EDIT_EDGE_PX = 10
_MIN_EDIT_SIZE_PX = 40
_EDIT_HANDLE_RADIUS_PX = 4


class OverlayWindowStyleAdapter(Protocol):
    def apply(self, window_id: int, *, click_through: bool) -> None: ...

    def show_no_activate(self, window_id: int) -> None: ...

    def is_foreground(self, window_id: int) -> bool: ...

    def exclude_from_capture(self, window_id: int) -> None: ...


class _OverlayCardFrame(QFrame):
    clicked = Signal(str)

    def __init__(self, region_id: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._region_id = region_id

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if (
            event.button() is Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit(self._region_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class TranslationOverlayWindow(QWidget):
    card_selected = Signal(str)
    learning_item_toggled = Signal(object, str, str, bool)
    settings_edited = Signal(object)

    def __init__(
        self,
        style_adapter: OverlayWindowStyleAdapter | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._style_adapter = style_adapter
        self._view: OverlayView | None = None
        self._window: GameWindow | None = None
        self._mode = OverlayMode.HIDDEN
        self._drag_kind: str | None = None
        self._drag_start_global = None
        self._drag_start_geometry = None
        self.setObjectName("translationOverlay")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMouseTracking(True)

        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(8, 8, 8, 8)
        self._root.setSpacing(6)
        self.setStyleSheet(
            "#translationOverlay { background: rgba(15, 23, 42, 220); "
            "color: #f8fafc; border: 1px solid rgba(148, 163, 184, 180); "
            "border-radius: 10px; }"
        )

    @property
    def view(self) -> OverlayView | None:
        return self._view

    def apply_view(self, view: OverlayView, window: GameWindow) -> None:
        if not isinstance(view, OverlayView):
            raise TypeError("view must be OverlayView.")
        if not isinstance(window, GameWindow):
            raise TypeError("window must be GameWindow.")
        if not view.target.matches_window(window):
            self.clear()
            raise ValueError(
                "overlay target does not match the current live game window."
            )
        if self._view == view and self._window == window:
            return
        same_cards_and_settings = (
            self._view is not None
            and self._view.settings == view.settings
            and self._view.cards == view.cards
        )
        self._view = view
        self._window = window
        if not same_cards_and_settings:
            self._replace_cards(view)
        rect = overlay_screen_rect(window, view.settings)
        geometry = (rect.x, rect.y, rect.width, rect.height)
        if self.geometry().getRect() != geometry:
            self.setGeometry(*geometry)
        if not math.isclose(
            self.windowOpacity(),
            view.settings.opacity,
            rel_tol=0.0,
            abs_tol=1e-9,
        ):
            self.setWindowOpacity(view.settings.opacity)
        self.set_mode(view.settings.mode)

    def set_mode(self, mode: OverlayMode) -> None:
        if not isinstance(mode, OverlayMode):
            raise TypeError("mode must be OverlayMode.")
        if mode is self._mode:
            hidden = mode in (OverlayMode.HIDDEN, OverlayMode.DISABLED)
            if hidden:
                if self.isVisible():
                    self.hide()
            elif not self.isVisible():
                click_through = mode is OverlayMode.VISIBLE
                self._apply_native_style(click_through=click_through)
                self.show()
                if self._style_adapter is not None:
                    self._style_adapter.show_no_activate(int(self.winId()))
            return
        self._mode = mode
        self.setProperty("editingAffordance", mode is OverlayMode.EDITING)
        self.update()
        hidden = mode in (OverlayMode.HIDDEN, OverlayMode.DISABLED)
        click_through = mode in (
            OverlayMode.HIDDEN,
            OverlayMode.VISIBLE,
            OverlayMode.DISABLED,
        )
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents,
            click_through,
        )
        self._set_cards_transparent(mode is OverlayMode.EDITING)
        if hidden:
            self.hide()
            return
        self._apply_native_style(click_through=click_through)
        self.show()
        if self._style_adapter is not None:
            self._style_adapter.show_no_activate(int(self.winId()))

    def clear(self) -> None:
        if (
            self._view is None
            and self._window is None
            and self._mode is OverlayMode.HIDDEN
            and self._drag_kind is None
            and self._root.count() == 0
            and not self.isVisible()
        ):
            return
        self._view = None
        self._window = None
        self._mode = OverlayMode.HIDDEN
        self.setProperty("editingAffordance", False)
        self._reset_drag()
        self._clear_layout()
        self.hide()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._mode is not OverlayMode.EDITING:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = QColor("#f59e0b")
        painter.setPen(QPen(accent, 3))
        border = self.rect().adjusted(2, 2, -3, -3)
        painter.drawRoundedRect(border, 8, 8)
        painter.setPen(QPen(QColor("#fff7ed"), 1))
        painter.setBrush(accent)
        radius = _EDIT_HANDLE_RADIUS_PX
        points = (
            (border.left(), border.top()),
            (border.center().x(), border.top()),
            (border.right(), border.top()),
            (border.left(), border.center().y()),
            (border.right(), border.center().y()),
            (border.left(), border.bottom()),
            (border.center().x(), border.bottom()),
            (border.right(), border.bottom()),
        )
        for x, y in points:
            painter.drawRect(x - radius, y - radius, radius * 2, radius * 2)
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            self._mode is OverlayMode.EDITING
            and event.button() is Qt.MouseButton.LeftButton
            and self._view is not None
            and self._window is not None
        ):
            self._drag_kind = _edit_hit_kind(
                event.position().x(),
                event.position().y(),
                self.width(),
                self.height(),
            )
            self._drag_start_global = event.globalPosition().toPoint()
            self._drag_start_geometry = self.geometry()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            self._drag_kind is not None
            and self._drag_start_global is not None
            and self._drag_start_geometry is not None
            and self._window is not None
        ):
            current = event.globalPosition().toPoint()
            delta_x = current.x() - self._drag_start_global.x()
            delta_y = current.y() - self._drag_start_global.y()
            geometry = _transform_edit_geometry(
                self._drag_start_geometry.getRect(),
                self._drag_kind,
                delta_x,
                delta_y,
                self._window,
            )
            self.setGeometry(*geometry)
            event.accept()
            return
        if self._mode is OverlayMode.EDITING:
            kind = _edit_hit_kind(
                event.position().x(),
                event.position().y(),
                self.width(),
                self.height(),
            )
            self.setCursor(_edit_cursor(kind))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() is Qt.MouseButton.LeftButton and self._drag_kind is not None:
            self._finish_geometry_edit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _replace_cards(self, view: OverlayView) -> None:
        self._clear_layout()
        for card in view.cards:
            panel = _OverlayCardFrame(card.region_id, self)
            panel.setObjectName(f"overlayCard-{card.region_id}")
            panel.setProperty("region_id", card.region_id)
            panel.setProperty("overlayCard", True)
            panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            panel.clicked.connect(self._card_clicked)
            panel.setStyleSheet(
                'QFrame[overlayCard="true"] { '
                "background: rgba(30, 41, 59, 238); "
                "border: 1px solid rgba(148, 163, 184, 150); "
                "border-radius: 7px; padding: 4px; } "
                "QLabel { background: transparent; border: none; padding: 0; } "
                "QCheckBox { background: transparent; border: none; padding: 0; }"
            )
            card_layout = QVBoxLayout(panel)
            title = QLabel(card.region_name, panel)
            title.setObjectName("overlayRegionTitle")
            title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            title.setTextFormat(Qt.TextFormat.PlainText)
            title.setStyleSheet("font-weight: 700; color: #bfdbfe;")
            source = QLabel(card.source_text, panel)
            source.setObjectName("overlaySourceText")
            source.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            source.setTextFormat(Qt.TextFormat.PlainText)
            source.setWordWrap(True)
            source.setStyleSheet("color: #cbd5e1;")
            translation = QLabel(card.translation, panel)
            translation.setObjectName("overlayTranslationText")
            translation.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                True,
            )
            translation.setTextFormat(Qt.TextFormat.PlainText)
            translation.setWordWrap(True)
            translation.setStyleSheet(
                "color: #f8fafc;"
                if not card.provisional
                else "color: #fde68a; font-style: italic;"
            )
            card_layout.addWidget(title)
            card_layout.addWidget(source)
            card_layout.addWidget(translation)
            details_by_id = {
                detail.item_id: detail for detail in card.stage2_details
            }
            for learning_item in card.stage1_items:
                learning = QCheckBox(
                    f"{learning_item.surface_text} · {learning_item.meaning}",
                    panel,
                )
                learning.setObjectName("learningItemCheck")
                learning.setChecked(
                    learning_item.item_id in card.marked_unknown_item_ids
                )
                learning.setStyleSheet(
                    "QCheckBox { color: #bbf7d0; background: transparent; "
                    "font-weight: 600; }"
                )
                learning.toggled.connect(
                    partial(
                        self._learning_item_toggled,
                        card.correlation,
                        card.region_id,
                        learning_item.item_id,
                    )
                )
                card_layout.addWidget(learning)

                detail = details_by_id.get(learning_item.item_id)
                if detail is None:
                    continue
                explanation = QLabel(detail.explanation, panel)
                explanation.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                    True,
                )
                explanation.setTextFormat(Qt.TextFormat.PlainText)
                explanation.setWordWrap(True)
                explanation.setStyleSheet(
                    "color: #e2e8f0; background: transparent;"
                )
                card_layout.addWidget(explanation)
                if detail.related_items:
                    related_count = QLabel(
                        f"관련 표현 {len(detail.related_items)}개",
                        panel,
                    )
                    related_count.setAttribute(
                        Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                        True,
                    )
                    related_count.setTextFormat(Qt.TextFormat.PlainText)
                    related_count.setStyleSheet(
                        "color: #cbd5e1; background: transparent;"
                    )
                    card_layout.addWidget(related_count)
            self._root.addWidget(panel)
        self._root.addStretch(1)
        self._set_cards_transparent(self._mode is OverlayMode.EDITING)

    def _clear_layout(self) -> None:
        while self._root.count():
            item = self._root.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _apply_native_style(self, *, click_through: bool) -> None:
        if self._style_adapter is not None:
            self._style_adapter.apply(
                int(self.winId()),
                click_through=click_through,
            )

    def _card_clicked(self, region_id: str) -> None:
        if self._mode is OverlayMode.INTERACTIVE:
            self.card_selected.emit(region_id)

    def _learning_item_toggled(
        self,
        correlation: object,
        region_id: str,
        item_id: str,
        checked: bool,
    ) -> None:
        if self._mode is OverlayMode.INTERACTIVE:
            self.learning_item_toggled.emit(
                correlation,
                region_id,
                item_id,
                checked,
            )

    def _set_cards_transparent(self, transparent: bool) -> None:
        for panel in self.findChildren(_OverlayCardFrame):
            panel.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents,
                transparent,
            )

    def _finish_geometry_edit(self) -> None:
        view = self._view
        window = self._window
        self._reset_drag()
        if view is None or window is None:
            return
        x, y, width, height = self.geometry().getRect()
        rect = NormalizedRect(
            x=(x - window.client_x) / window.client_width,
            y=(y - window.client_y) / window.client_height,
            width=width / window.client_width,
            height=height / window.client_height,
        )
        settings = replace(
            view.settings,
            mode=OverlayMode.EDITING,
            rect=rect,
            locked=False,
        )
        self._view = replace(view, settings=settings)
        self.settings_edited.emit(settings)

    def _reset_drag(self) -> None:
        self._drag_kind = None
        self._drag_start_global = None
        self._drag_start_geometry = None
        self.unsetCursor()


def _edit_hit_kind(
    x: float,
    y: float,
    width: int,
    height: int,
) -> str:
    west = x <= _EDIT_EDGE_PX
    east = x >= width - _EDIT_EDGE_PX
    north = y <= _EDIT_EDGE_PX
    south = y >= height - _EDIT_EDGE_PX
    vertical = "n" if north else "s" if south else ""
    horizontal = "w" if west else "e" if east else ""
    return vertical + horizontal or "move"


def _edit_cursor(kind: str) -> Qt.CursorShape:
    if kind == "move":
        return Qt.CursorShape.SizeAllCursor
    if kind in {"n", "s"}:
        return Qt.CursorShape.SizeVerCursor
    if kind in {"e", "w"}:
        return Qt.CursorShape.SizeHorCursor
    if kind in {"nw", "se"}:
        return Qt.CursorShape.SizeFDiagCursor
    return Qt.CursorShape.SizeBDiagCursor


def _transform_edit_geometry(
    geometry: tuple[int, int, int, int],
    kind: str,
    delta_x: int,
    delta_y: int,
    window: GameWindow,
) -> tuple[int, int, int, int]:
    x, y, width, height = geometry
    left, top = x, y
    right, bottom = x + width, y + height
    client_left = window.client_x
    client_top = window.client_y
    client_right = client_left + window.client_width
    client_bottom = client_top + window.client_height
    minimum_width = min(_MIN_EDIT_SIZE_PX, window.client_width)
    minimum_height = min(_MIN_EDIT_SIZE_PX, window.client_height)

    if kind == "move":
        left = max(client_left, min(left + delta_x, client_right - width))
        top = max(client_top, min(top + delta_y, client_bottom - height))
        return left, top, width, height
    if "w" in kind:
        left = max(client_left, min(left + delta_x, right - minimum_width))
    if "e" in kind:
        right = min(client_right, max(right + delta_x, left + minimum_width))
    if "n" in kind:
        top = max(client_top, min(top + delta_y, bottom - minimum_height))
    if "s" in kind:
        bottom = min(client_bottom, max(bottom + delta_y, top + minimum_height))
    return left, top, right - left, bottom - top


__all__ = ["OverlayWindowStyleAdapter", "TranslationOverlayWindow"]
