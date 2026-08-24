from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from game_translator.domain.models import (
    CapturedFrame,
    NormalizedRect,
    PixelFormat,
    RegionType,
)
from game_translator.domain.profile import OcrRegion

_MIN_REGION_SIZE = 0.01
_HANDLE_SIZE = 12.0
_HANDLE_HIT_PADDING = 5.0
_EDGE_HIT_MARGIN = 7.0

_REGION_COLORS = {
    RegionType.DIALOGUE: QColor("#2f80ed"),
    RegionType.CHOICE: QColor("#27ae60"),
    RegionType.BATTLE: QColor("#eb5757"),
    RegionType.DESCRIPTION: QColor("#9b51e0"),
    RegionType.MENU: QColor("#f2994a"),
    RegionType.CUSTOM: QColor("#00a3a3"),
}


class RegionCanvas(QWidget):
    """Display an owned client image and edit normalized OCR rectangles."""

    selected_rect_changed = Signal(object)
    region_selected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("profileRegionCanvas")
        self.setMinimumSize(480, 320)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(
            "영역 안쪽을 드래그하면 이동하고, 흰색 손잡이나 테두리를 "
            "드래그하면 크기를 바꿀 수 있습니다."
        )
        self.setStyleSheet("background: #16191f; border: 1px solid #3b4048;")

        self._image: QImage | None = None
        self._regions: tuple[OcrRegion, ...] = ()
        self._default_region_id: str | None = None
        self._selected_region_id: str | None = None
        self._drag_mode: str | None = None
        self._drag_start_point: QPointF | None = None
        self._drag_start_rect: NormalizedRect | None = None

    @property
    def selected_region_id(self) -> str | None:
        return self._selected_region_id

    @property
    def regions(self) -> tuple[OcrRegion, ...]:
        return self._regions

    def set_frame(self, frame: CapturedFrame | None) -> None:
        if frame is None:
            self._image = None
            self.update()
            return
        if frame.pixel_format is not PixelFormat.BGRA8:
            raise ValueError("영역 편집 미리보기는 BGRA8 프레임만 지원합니다.")
        borrowed = QImage(
            frame.data,
            frame.width,
            frame.height,
            frame.stride,
            QImage.Format.Format_ARGB32,
        )
        self._image = borrowed.copy().convertToFormat(QImage.Format.Format_RGB32)
        self.update()

    def set_regions(
        self,
        regions: Iterable[OcrRegion],
        *,
        default_region_id: str | None = None,
    ) -> None:
        values = tuple(regions)
        if any(not isinstance(region, OcrRegion) for region in values):
            raise TypeError("regions에는 OcrRegion만 사용할 수 있습니다.")
        self._regions = values
        self._default_region_id = default_region_id
        ids = {region.id for region in values}
        if self._selected_region_id not in ids:
            self._selected_region_id = None
        self.update()

    def set_selected_region(self, region_id: str | None) -> None:
        if region_id is not None and region_id not in {
            region.id for region in self._regions
        }:
            raise ValueError("선택할 영역을 찾을 수 없습니다.")
        self._selected_region_id = region_id
        self._reset_drag()
        self.update()

    def image_display_rect(self) -> QRectF:
        """Return the image rectangle inside the letterboxed widget."""

        image = self._image
        if image is None or image.width() <= 0 or image.height() <= 0:
            return QRectF()
        available_width = float(self.width())
        available_height = float(self.height())
        if available_width <= 0 or available_height <= 0:
            return QRectF()
        scale = min(
            available_width / image.width(),
            available_height / image.height(),
        )
        width = image.width() * scale
        height = image.height() * scale
        return QRectF(
            (available_width - width) / 2,
            (available_height - height) / 2,
            width,
            height,
        )

    def normalized_to_view(self, rect: NormalizedRect) -> QRectF:
        image_rect = self.image_display_rect()
        if image_rect.isEmpty():
            return QRectF()
        return QRectF(
            image_rect.left() + (rect.x * image_rect.width()),
            image_rect.top() + (rect.y * image_rect.height()),
            rect.width * image_rect.width(),
            rect.height * image_rect.height(),
        )

    def view_to_normalized(self, rect: QRectF) -> NormalizedRect:
        image_rect = self.image_display_rect()
        if image_rect.isEmpty():
            raise ValueError("캡처 화면이 없어 좌표를 변환할 수 없습니다.")
        clipped = rect.normalized().intersected(image_rect)
        if clipped.isEmpty():
            raise ValueError("영역이 캡처 화면과 겹치지 않습니다.")
        left = _clamp((clipped.left() - image_rect.left()) / image_rect.width())
        top = _clamp((clipped.top() - image_rect.top()) / image_rect.height())
        right = _clamp((clipped.right() - image_rect.left()) / image_rect.width())
        bottom = _clamp((clipped.bottom() - image_rect.top()) / image_rect.height())
        return _make_normalized_rect(left, top, right, bottom)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#16191f"))
        image_rect = self.image_display_rect()
        if self._image is None or image_rect.isEmpty():
            painter.setPen(QColor("#aeb4bf"))
            painter.drawText(
                self.rect(),
                Qt.AlignmentFlag.AlignCenter,
                "번역 대상 화면을 가져오면 영역을 조정할 수 있습니다.",
            )
            return

        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(image_rect, self._image)
        for region in self._regions:
            self._paint_region(painter, region)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() is not Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        point = event.position()
        if not self.image_display_rect().contains(point):
            return

        selected = self._selected_region()
        if selected is not None:
            handle = self._hit_handle(point, self.normalized_to_view(selected.rect))
            if handle is not None:
                self._begin_drag(handle, point, selected.rect)
                event.accept()
                return

        hit = self._region_at(point)
        if hit is None:
            return
        if hit.id != self._selected_region_id:
            self._selected_region_id = hit.id
            self.region_selected.emit(hit.id)
            self.update()
        self._begin_drag("move", point, hit.rect)
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        point = event.position()
        if self._drag_mode is None:
            self._update_cursor(point)
            return
        if self._drag_start_point is None or self._drag_start_rect is None:
            return
        image_rect = self.image_display_rect()
        if image_rect.isEmpty():
            return
        delta_x = (point.x() - self._drag_start_point.x()) / image_rect.width()
        delta_y = (point.y() - self._drag_start_point.y()) / image_rect.height()
        updated = _transform_rect(
            self._drag_start_rect,
            self._drag_mode,
            delta_x,
            delta_y,
        )
        self._replace_selected_rect(updated)
        self.selected_rect_changed.emit(updated)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() is Qt.MouseButton.LeftButton and self._drag_mode is not None:
            self._reset_drag()
            self._update_cursor(event.position())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        if self._drag_mode is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def _paint_region(self, painter: QPainter, region: OcrRegion) -> None:
        view_rect = self.normalized_to_view(region.rect)
        color = QColor(_REGION_COLORS[region.region_type])
        if not region.enabled:
            color.setAlpha(105)
        fill = QColor(color)
        fill.setAlpha(48 if region.enabled else 24)
        selected = region.id == self._selected_region_id
        painter.setBrush(fill)
        painter.setPen(QPen(color, 3.0 if selected else 2.0))
        painter.drawRect(view_rect)

        badges: list[str] = []
        if region.id == self._default_region_id:
            badges.append("기본")
        elif region.is_additional_target:
            badges.append("함께 번역")
        if not region.enabled:
            badges.append("꺼짐")
        suffix = f" · {' · '.join(badges)}" if badges else ""
        label = f"{region.name}{suffix}"
        label_rect = QRectF(
            view_rect.left(),
            max(self.image_display_rect().top(), view_rect.top() - 24),
            max(100.0, view_rect.width()),
            22.0,
        )
        painter.fillRect(label_rect, QColor(12, 16, 22, 205))
        painter.setPen(QColor("#ffffff"))
        painter.drawText(
            label_rect.adjusted(5, 0, -5, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )
        if selected:
            self._paint_handles(painter, view_rect, self.image_display_rect())

    @staticmethod
    def _paint_handles(
        painter: QPainter,
        rect: QRectF,
        image_rect: QRectF,
    ) -> None:
        painter.setBrush(QColor("#ffffff"))
        painter.setPen(QPen(QColor("#151922"), 2.0))
        for point in _visible_handle_points(rect, image_rect, _HANDLE_SIZE).values():
            painter.drawEllipse(
                QRectF(
                    point.x() - (_HANDLE_SIZE / 2),
                    point.y() - (_HANDLE_SIZE / 2),
                    _HANDLE_SIZE,
                    _HANDLE_SIZE,
                )
            )

    def _selected_region(self) -> OcrRegion | None:
        return next(
            (
                region
                for region in self._regions
                if region.id == self._selected_region_id
            ),
            None,
        )

    def _region_at(self, point: QPointF) -> OcrRegion | None:
        ordered = list(self._regions)
        selected = self._selected_region()
        if selected is not None:
            ordered = [region for region in ordered if region.id != selected.id]
            ordered.append(selected)
        return next(
            (
                region
                for region in reversed(ordered)
                if self.normalized_to_view(region.rect).contains(point)
            ),
            None,
        )

    def _replace_selected_rect(self, rect: NormalizedRect) -> None:
        selected_id = self._selected_region_id
        if selected_id is None:
            return
        self._regions = tuple(
            replace(region, rect=rect) if region.id == selected_id else region
            for region in self._regions
        )
        self.update()

    def _begin_drag(
        self,
        mode: str,
        point: QPointF,
        rect: NormalizedRect,
    ) -> None:
        self._drag_mode = mode
        self._drag_start_point = QPointF(point)
        self._drag_start_rect = rect
        self.setCursor(_cursor_for_mode(mode))

    def _reset_drag(self) -> None:
        self._drag_mode = None
        self._drag_start_point = None
        self._drag_start_rect = None

    def _hit_handle(self, point: QPointF, rect: QRectF) -> str | None:
        radius = (_HANDLE_SIZE / 2) + _HANDLE_HIT_PADDING
        handles = _visible_handle_points(
            rect,
            self.image_display_rect(),
            _HANDLE_SIZE,
        )
        for name, handle in handles.items():
            if (
                abs(point.x() - handle.x()) <= radius
                and abs(point.y() - handle.y()) <= radius
            ):
                return name
        inside_horizontal_span = rect.left() <= point.x() <= rect.right()
        inside_vertical_span = rect.top() <= point.y() <= rect.bottom()
        if inside_horizontal_span and abs(point.y() - rect.top()) <= _EDGE_HIT_MARGIN:
            return "n"
        if inside_horizontal_span and abs(point.y() - rect.bottom()) <= _EDGE_HIT_MARGIN:
            return "s"
        if inside_vertical_span and abs(point.x() - rect.left()) <= _EDGE_HIT_MARGIN:
            return "w"
        if inside_vertical_span and abs(point.x() - rect.right()) <= _EDGE_HIT_MARGIN:
            return "e"
        return None

    def _update_cursor(self, point: QPointF) -> None:
        selected = self._selected_region()
        if selected is not None:
            handle = self._hit_handle(point, self.normalized_to_view(selected.rect))
            if handle is not None:
                self.setCursor(_cursor_for_mode(handle))
                return
        if self._region_at(point) is not None:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.unsetCursor()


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


def _visible_handle_points(
    rect: QRectF,
    bounds: QRectF,
    handle_size: float,
) -> dict[str, QPointF]:
    """Keep resize handles fully visible without changing the saved ROI."""

    radius = (handle_size / 2) + 1.0  # Include the 2 px outline in the bounds.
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
            _clamp(point.x(), minimum_x, maximum_x),
            _clamp(point.y(), minimum_y, maximum_y),
        )
        for name, point in _handle_points(rect).items()
    }


def _cursor_for_mode(mode: str) -> Qt.CursorShape:
    if mode == "move":
        return Qt.CursorShape.SizeAllCursor
    if mode in {"n", "s"}:
        return Qt.CursorShape.SizeVerCursor
    if mode in {"e", "w"}:
        return Qt.CursorShape.SizeHorCursor
    if mode in {"nw", "se"}:
        return Qt.CursorShape.SizeFDiagCursor
    return Qt.CursorShape.SizeBDiagCursor


def _transform_rect(
    rect: NormalizedRect,
    mode: str,
    delta_x: float,
    delta_y: float,
) -> NormalizedRect:
    left = rect.x
    top = rect.y
    right = rect.x + rect.width
    bottom = rect.y + rect.height
    minimum_width = min(_MIN_REGION_SIZE, rect.width)
    minimum_height = min(_MIN_REGION_SIZE, rect.height)
    if mode == "move":
        left = _clamp(rect.x + delta_x, 0.0, 1.0 - rect.width)
        top = _clamp(rect.y + delta_y, 0.0, 1.0 - rect.height)
        return _make_normalized_rect(
            left,
            top,
            left + rect.width,
            top + rect.height,
        )
    if "w" in mode:
        left = _clamp(rect.x + delta_x, 0.0, right - minimum_width)
    if "e" in mode:
        right = _clamp(right + delta_x, left + minimum_width, 1.0)
    if "n" in mode:
        top = _clamp(rect.y + delta_y, 0.0, bottom - minimum_height)
    if "s" in mode:
        bottom = _clamp(bottom + delta_y, top + minimum_height, 1.0)
    return _make_normalized_rect(left, top, right, bottom)


def _make_normalized_rect(
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> NormalizedRect:
    left = _clamp(left)
    top = _clamp(top)
    right = _clamp(right)
    bottom = _clamp(bottom)
    if right <= left or bottom <= top:
        raise ValueError("영역의 너비와 높이는 0보다 커야 합니다.")
    width = right - left
    height = bottom - top
    if left + width > 1.0:
        width = 1.0 - left
    if top + height > 1.0:
        height = 1.0 - top
    return NormalizedRect(x=left, y=top, width=width, height=height)


def _clamp(value: float, minimum: float = 0.0, maximum: float = 1.0) -> float:
    return max(minimum, min(value, maximum))


__all__ = ["RegionCanvas"]
