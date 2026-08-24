from __future__ import annotations

import math

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPaintEvent
from PySide6.QtWidgets import QWidget

from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.domain.models import GameWindow, PixelFormat
from game_translator.presentation.qt.translation_overlay import (
    OverlayWindowStyleAdapter,
)

_PATCH_PADDING_PX = 6
_TEXT_MARGIN_PX = 3
_MIN_FONT_PX = 12
_MAX_FONT_PX = 28


class InPlaceTranslationOverlayWindow(QWidget):
    """Click-through surface that replaces source text inside one game Region."""

    def __init__(
        self,
        style_adapter: OverlayWindowStyleAdapter | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._style_adapter = style_adapter
        self._snapshot: SourceVisualSnapshot | None = None
        self._translation = ""
        self._background_image = QImage()
        self._patch_image = QImage()
        self._text_rect = QRect()
        self._target_window_id: int | None = None
        self._foreground_timer = QTimer(self)
        self._foreground_timer.setInterval(100)
        self._foreground_timer.timeout.connect(self._check_foreground)
        self.setObjectName("inPlaceTranslationOverlay")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

    @property
    def snapshot(self) -> SourceVisualSnapshot | None:
        return self._snapshot

    @property
    def translation(self) -> str:
        return self._translation

    @property
    def background_image(self) -> QImage:
        return self._background_image.copy()

    @property
    def patch_image(self) -> QImage:
        return self._patch_image.copy()

    def apply_view(
        self,
        snapshot: SourceVisualSnapshot,
        translation: str,
        window: GameWindow,
    ) -> None:
        try:
            if not isinstance(snapshot, SourceVisualSnapshot):
                raise TypeError("snapshot must be SourceVisualSnapshot.")
            if not isinstance(translation, str):
                raise TypeError("translation must be a string.")
            if not translation.strip():
                raise ValueError("translation must be non-empty text.")
            if not isinstance(window, GameWindow):
                raise TypeError("window must be GameWindow.")
            if window.minimized:
                raise ValueError(
                    "in-place translation requires a restored target window."
                )
            pixel_rect = snapshot.pixel_rect
            if (
                pixel_rect.right > window.client_width
                or pixel_rect.bottom > window.client_height
            ):
                raise ValueError("snapshot pixel_rect must fit inside the target client.")
            if snapshot.background.pixel_format is not PixelFormat.BGRA8:
                raise ValueError("in-place translation requires a BGRA8 background.")
            is_foreground = getattr(self._style_adapter, "is_foreground", None)
            if callable(is_foreground) and not is_foreground(window.window_id):
                raise ValueError(
                    "in-place translation requires the target foreground window."
                )
            background_image = _owned_background_image(snapshot)
            patch_image = _content_patch_image(snapshot, background_image)
            text_rect = _translation_text_rect(snapshot)
            geometry = (
                window.client_x + pixel_rect.x,
                window.client_y + pixel_rect.y,
                pixel_rect.width,
                pixel_rect.height,
            )
        except Exception:
            self.clear()
            raise

        self._snapshot = snapshot
        self._translation = translation
        self._background_image = background_image
        self._patch_image = patch_image
        self._text_rect = text_rect
        self._target_window_id = window.window_id
        if self.geometry().getRect() != geometry:
            self.setGeometry(*geometry)
        try:
            if not self.isVisible():
                self._apply_native_style()
                self.show()
                if self._style_adapter is not None:
                    self._style_adapter.show_no_activate(int(self.winId()))
            if callable(is_foreground):
                self._foreground_timer.start()
        except Exception:
            self.clear()
            raise
        self.update()

    def clear(self) -> None:
        self._snapshot = None
        self._translation = ""
        self._background_image = QImage()
        self._patch_image = QImage()
        self._text_rect = QRect()
        self._target_window_id = None
        self._foreground_timer.stop()
        self.hide()
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._snapshot is None or self._patch_image.isNull():
            event.accept()
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.drawImage(0, 0, self._patch_image)

        font = QFont(self.font())
        font.setPixelSize(_translation_font_size(self._snapshot))
        font.setWeight(QFont.Weight.DemiBold)
        painter.setFont(font)
        flags = int(
            Qt.AlignmentFlag.AlignLeft
            | Qt.AlignmentFlag.AlignTop
            | Qt.TextFlag.TextWordWrap
        )
        for offset_x, offset_y in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            painter.setPen(QColor(0, 0, 0, 220))
            painter.drawText(
                self._text_rect.translated(offset_x, offset_y),
                flags,
                self._translation,
            )
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(self._text_rect, flags, self._translation)
        painter.end()
        event.accept()

    def _apply_native_style(self) -> None:
        if self._style_adapter is not None:
            self._style_adapter.apply(
                int(self.winId()),
                click_through=True,
            )
            exclude_from_capture = getattr(
                self._style_adapter,
                "exclude_from_capture",
                None,
            )
            if callable(exclude_from_capture):
                exclude_from_capture(int(self.winId()))

    def _check_foreground(self) -> None:
        target_window_id = self._target_window_id
        is_foreground = getattr(self._style_adapter, "is_foreground", None)
        if target_window_id is None or not callable(is_foreground):
            return
        try:
            current = is_foreground(target_window_id)
        except Exception:
            current = False
        if not current:
            self.clear()


def _owned_background_image(snapshot: SourceVisualSnapshot) -> QImage:
    frame = snapshot.background
    borrowed = QImage(
        frame.data,
        frame.width,
        frame.height,
        frame.stride,
        QImage.Format.Format_ARGB32,
    )
    owned = borrowed.copy()
    if owned.isNull():
        raise ValueError("snapshot background could not be converted to QImage.")
    return owned


def _content_patch_image(
    snapshot: SourceVisualSnapshot,
    background: QImage,
) -> QImage:
    patch = QImage(
        background.width(),
        background.height(),
        QImage.Format.Format_ARGB32,
    )
    patch.fill(Qt.GlobalColor.transparent)
    bounds = snapshot.content_bounds
    left = max(0, math.floor(bounds.left) - _PATCH_PADDING_PX)
    top = max(0, math.floor(bounds.top) - _PATCH_PADDING_PX)
    right = min(background.width(), math.ceil(bounds.right) + _PATCH_PADDING_PX)
    bottom = min(background.height(), math.ceil(bounds.bottom) + _PATCH_PADDING_PX)
    source_rect = QRect(left, top, right - left, bottom - top)
    painter = QPainter(patch)
    painter.drawImage(source_rect, background, source_rect)
    painter.end()
    return patch


def _translation_text_rect(snapshot: SourceVisualSnapshot) -> QRect:
    bounds = snapshot.content_bounds
    width = snapshot.background.width
    height = snapshot.background.height
    left = max(_TEXT_MARGIN_PX, math.floor(bounds.left))
    top = max(_TEXT_MARGIN_PX, math.floor(bounds.top))
    right = max(left + 1, width - _TEXT_MARGIN_PX)
    bottom = max(top + 1, height - _TEXT_MARGIN_PX)
    return QRect(left, top, right - left, bottom - top)


def _translation_font_size(snapshot: SourceVisualSnapshot) -> int:
    content_height = snapshot.content_bounds.height
    return max(
        _MIN_FONT_PX,
        min(_MAX_FONT_PX, round(content_height * 0.55)),
    )


__all__ = ["InPlaceTranslationOverlayWindow"]
