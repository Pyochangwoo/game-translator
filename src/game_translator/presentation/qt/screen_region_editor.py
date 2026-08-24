from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from game_translator.domain.models import GameWindow, NormalizedRect

_HANDLE_SIZE = 14.0
_HIT_MARGIN = 10.0
_MINIMUM_PIXELS = 16.0


class ScreenRegionEditorOverlay(QWidget):
    """Interactive translucent editor aligned to one live game Client area."""

    confirmed = Signal(object)
    cancelled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, _window_flags())
        self.setObjectName("screenRegionEditorOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._target: GameWindow | None = None
        self._rect: NormalizedRect | None = None
        self._drag_mode: str | None = None
        self._drag_start: QPointF | None = None
        self._drag_rect: NormalizedRect | None = None

    @property
    def selected_rect(self) -> NormalizedRect | None:
        return self._rect

    @property
    def target(self) -> GameWindow | None:
        return self._target

    def open_for(self, target: GameWindow, rect: NormalizedRect) -> None:
        if not isinstance(target, GameWindow):
            raise TypeError("target must be GameWindow.")
        if target.minimized:
            raise ValueError("a minimized game window cannot be edited.")
        if not isinstance(rect, NormalizedRect):
            raise TypeError("rect must be NormalizedRect.")
        self._target = target
        self._rect = rect
        self._reset_drag()
        self.setGeometry(
            target.client_x,
            target.client_y,
            target.client_width,
            target.client_height,
        )
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.update()

    def matches(self, window: GameWindow | None) -> bool:
        target = self._target
        return (
            target is not None
            and window is not None
            and not window.minimized
            and target.window_id == window.window_id
            and target.process_id == window.process_id
            and target.client_x == window.client_x
            and target.client_y == window.client_y
            and target.client_width == window.client_width
            and target.client_height == window.client_height
            and target.dpi == window.dpi
        )

    def cancel(self) -> None:
        if not self.isVisible() and self._target is None:
            return
        self.hide()
        self._target = None
        self._rect = None
        self._reset_drag()
        self.cancelled.emit()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(3, 7, 18, 132))
        selected = self._view_rect()
        if selected.isEmpty():
            return
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        painter.fillRect(selected, QColor(0, 0, 0, 0))
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setBrush(QColor(47, 128, 237, 36))
        painter.setPen(QPen(QColor("#60a5fa"), 3.0))
        painter.drawRect(selected)
        banner = QRectF(12, 12, max(320, min(self.width() - 24, 720)), 52)
        painter.fillRect(banner, QColor(15, 23, 42, 225))
        painter.setPen(QColor("#ffffff"))
        painter.drawText(
            banner.adjusted(12, 0, -12, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            "드래그: 새 영역 · 상자 안: 이동 · 손잡이/테두리: 크기 조절\n"
            "Enter: 적용 · Esc: 취소",
        )
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(QPen(QColor("#0f172a"), 2.0))
        for point in _visible_handle_points(selected, QRectF(self.rect())).values():
            painter.drawEllipse(
                QRectF(
                    point.x() - (_HANDLE_SIZE / 2),
                    point.y() - (_HANDLE_SIZE / 2),
                    _HANDLE_SIZE,
                    _HANDLE_SIZE,
                )
            )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() is not Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        point = event.position()
        selected = self._view_rect()
        mode = (
            None
            if selected.isEmpty()
            else _hit_mode(point, selected, QRectF(self.rect()))
        )
        if mode is None and selected.contains(point):
            mode = "move"
        if mode is None:
            self._drag_mode = "draw"
            self._drag_start = QPointF(point)
            self._drag_rect = None
            event.accept()
            return
        self._drag_mode = mode
        self._drag_start = QPointF(point)
        self._drag_rect = self._rect
        self.setCursor(_cursor(mode))
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = event.position()
        if self._drag_mode is None:
            selected = self._view_rect()
            mode = (
                None
                if selected.isEmpty()
                else _hit_mode(point, selected, QRectF(self.rect()))
            )
            if mode is None and selected.contains(point):
                mode = "move"
            if mode is None:
                self.setCursor(Qt.CursorShape.CrossCursor)
            else:
                self.setCursor(_cursor(mode))
            return
        if self._drag_start is None:
            return
        if self._drag_mode == "draw":
            self._rect = _normalized_from_points(
                self._drag_start,
                point,
                self.width(),
                self.height(),
            )
        elif self._drag_rect is not None:
            self._rect = _transform(
                self._drag_rect,
                self._drag_mode,
                (point.x() - self._drag_start.x()) / max(1, self.width()),
                (point.y() - self._drag_start.y()) / max(1, self.height()),
                self.width(),
                self.height(),
            )
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() is Qt.MouseButton.LeftButton and self._drag_mode is not None:
            self._reset_drag()
            self.setCursor(Qt.CursorShape.CrossCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            selected = self._rect
            if selected is not None:
                self.hide()
                self._target = None
                self._rect = None
                self._reset_drag()
                self.confirmed.emit(selected)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)

    def _view_rect(self) -> QRectF:
        rect = self._rect
        if rect is None:
            return QRectF()
        return QRectF(
            rect.x * self.width(),
            rect.y * self.height(),
            rect.width * self.width(),
            rect.height * self.height(),
        )

    def _reset_drag(self) -> None:
        self._drag_mode = None
        self._drag_start = None
        self._drag_rect = None


def _window_flags() -> Qt.WindowType:
    return (
        Qt.WindowType.Tool
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.WindowStaysOnTopHint
    )


def _handle_points(rect: QRectF) -> dict[str, QPointF]:
    return {
        "nw": rect.topLeft(),
        "n": QPointF(rect.center().x(), rect.top()),
        "ne": rect.topRight(),
        "e": QPointF(rect.right(), rect.center().y()),
        "se": rect.bottomRight(),
        "s": QPointF(rect.center().x(), rect.bottom()),
        "sw": rect.bottomLeft(),
        "w": QPointF(rect.left(), rect.center().y()),
    }


def _visible_handle_points(rect: QRectF, bounds: QRectF) -> dict[str, QPointF]:
    radius = (_HANDLE_SIZE / 2) + 1.0  # Include the 2 px outline in the bounds.
    minimum_x = bounds.left() + radius
    maximum_x = bounds.right() - radius
    minimum_y = bounds.top() + radius
    maximum_y = bounds.bottom() - radius
    if maximum_x < minimum_x:
        minimum_x = maximum_x = bounds.center().x()
    if maximum_y < minimum_y:
        minimum_y = maximum_y = bounds.center().y()
    return {
        name: QPointF(
            max(minimum_x, min(handle.x(), maximum_x)),
            max(minimum_y, min(handle.y(), maximum_y)),
        )
        for name, handle in _handle_points(rect).items()
    }


def _hit_mode(point: QPointF, rect: QRectF, bounds: QRectF) -> str | None:
    for name, handle in _visible_handle_points(rect, bounds).items():
        if (
            abs(point.x() - handle.x()) <= _HIT_MARGIN
            and abs(point.y() - handle.y()) <= _HIT_MARGIN
        ):
            return name
    if rect.left() <= point.x() <= rect.right():
        if abs(point.y() - rect.top()) <= _HIT_MARGIN:
            return "n"
        if abs(point.y() - rect.bottom()) <= _HIT_MARGIN:
            return "s"
    if rect.top() <= point.y() <= rect.bottom():
        if abs(point.x() - rect.left()) <= _HIT_MARGIN:
            return "w"
        if abs(point.x() - rect.right()) <= _HIT_MARGIN:
            return "e"
    return None


def _cursor(mode: str) -> Qt.CursorShape:
    if mode == "move":
        return Qt.CursorShape.SizeAllCursor
    if mode in {"n", "s"}:
        return Qt.CursorShape.SizeVerCursor
    if mode in {"e", "w"}:
        return Qt.CursorShape.SizeHorCursor
    if mode in {"nw", "se"}:
        return Qt.CursorShape.SizeFDiagCursor
    return Qt.CursorShape.SizeBDiagCursor


def _normalized_from_points(
    first: QPointF,
    second: QPointF,
    width: int,
    height: int,
) -> NormalizedRect:
    left = max(0.0, min(first.x(), second.x()))
    top = max(0.0, min(first.y(), second.y()))
    right = min(float(width), max(first.x(), second.x()))
    bottom = min(float(height), max(first.y(), second.y()))
    minimum_width = min(_MINIMUM_PIXELS, float(width))
    minimum_height = min(_MINIMUM_PIXELS, float(height))
    if right - left < minimum_width:
        right = min(float(width), left + minimum_width)
        left = max(0.0, right - minimum_width)
    if bottom - top < minimum_height:
        bottom = min(float(height), top + minimum_height)
        top = max(0.0, bottom - minimum_height)
    return NormalizedRect(
        x=left / width,
        y=top / height,
        width=(right - left) / width,
        height=(bottom - top) / height,
    )


def _transform(
    rect: NormalizedRect,
    mode: str,
    delta_x: float,
    delta_y: float,
    pixel_width: int,
    pixel_height: int,
) -> NormalizedRect:
    left, top = rect.x, rect.y
    right, bottom = rect.x + rect.width, rect.y + rect.height
    minimum_width = min(1.0, _MINIMUM_PIXELS / max(1, pixel_width))
    minimum_height = min(1.0, _MINIMUM_PIXELS / max(1, pixel_height))
    if mode == "move":
        left = max(0.0, min(rect.x + delta_x, 1.0 - rect.width))
        top = max(0.0, min(rect.y + delta_y, 1.0 - rect.height))
        right, bottom = left + rect.width, top + rect.height
    else:
        if "w" in mode:
            left = max(0.0, min(rect.x + delta_x, right - minimum_width))
        if "e" in mode:
            right = max(left + minimum_width, min(1.0, right + delta_x))
        if "n" in mode:
            top = max(0.0, min(rect.y + delta_y, bottom - minimum_height))
        if "s" in mode:
            bottom = max(top + minimum_height, min(1.0, bottom + delta_y))
    return NormalizedRect(left, top, right - left, bottom - top)


__all__ = ["ScreenRegionEditorOverlay"]
