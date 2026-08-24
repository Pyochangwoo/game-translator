from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QHideEvent, QImage, QShowEvent
from PySide6.QtWidgets import QLabel

from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    PixelRect,
)
from game_translator.domain.ocr import OcrBounds
from game_translator.presentation.qt.inplace_translation_overlay import (
    InPlaceTranslationOverlayWindow,
)


class FakeStyleAdapter:
    def __init__(self) -> None:
        self.applied: list[tuple[int, bool]] = []
        self.shown: list[int] = []
        self.foreground = True

    def apply(self, window_id: int, *, click_through: bool) -> None:
        self.applied.append((window_id, click_through))

    def show_no_activate(self, window_id: int) -> None:
        self.shown.append(window_id)

    def is_foreground(self, window_id: int) -> bool:
        del window_id
        return self.foreground


class FailingStyleAdapter(FakeStyleAdapter):
    def apply(self, window_id: int, *, click_through: bool) -> None:
        super().apply(window_id, click_through=click_through)
        raise OSError("injected native style failure")


class EventCountingSurface(InPlaceTranslationOverlayWindow):
    def __init__(self, style_adapter: FakeStyleAdapter) -> None:
        super().__init__(style_adapter)
        self.show_events = 0
        self.hide_events = 0

    def showEvent(self, event: QShowEvent) -> None:
        self.show_events += 1
        super().showEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self.hide_events += 1
        super().hideEvent(event)


def _window(**overrides: object) -> GameWindow:
    values: dict[str, object] = {
        "window_id": 901,
        "process_id": 902,
        "process_name": "game.exe",
        "window_class": "GameWindow",
        "title": "Game",
        "client_x": 100,
        "client_y": 200,
        "client_width": 320,
        "client_height": 180,
        "minimized": False,
        "dpi": 96,
    }
    values.update(overrides)
    return GameWindow(**values)  # type: ignore[arg-type]


def _snapshot(**overrides: object) -> SourceVisualSnapshot:
    width = 80
    height = 40
    pixel = b"\x10\x40\x80\xff"
    values: dict[str, object] = {
        "background": CapturedFrame(
            width=width,
            height=height,
            stride=width * 4,
            data=pixel * width * height,
            capture_ms=1.5,
        ),
        "pixel_rect": PixelRect(10, 20, width, height),
        "content_bounds": OcrBounds(8, 6, 45, 24),
        "cleanup_ms": 0.8,
    }
    values.update(overrides)
    return SourceVisualSnapshot(**values)  # type: ignore[arg-type]


def test_surface_uses_exact_client_pixel_geometry_and_always_clicks_through(
    qtbot,
) -> None:
    adapter = FakeStyleAdapter()
    surface = InPlaceTranslationOverlayWindow(adapter)
    qtbot.addWidget(surface)
    snapshot = _snapshot()

    surface.apply_view(snapshot, "문이 열려 있다.", _window())

    assert surface.isVisible()
    assert surface.geometry().getRect() == (110, 220, 80, 40)
    assert surface.snapshot == snapshot
    assert surface.translation == "문이 열려 있다."
    assert surface.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert surface.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert surface.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
    assert adapter.applied and adapter.applied[-1][1] is True
    assert adapter.shown == [adapter.applied[-1][0]]


def test_valid_next_payload_swaps_without_hiding_or_showing_again(qtbot) -> None:
    adapter = FakeStyleAdapter()
    surface = EventCountingSurface(adapter)
    qtbot.addWidget(surface)
    surface.apply_view(_snapshot(), "첫 번역", _window())
    assert surface.show_events == 1
    assert surface.hide_events == 0
    applied_count = len(adapter.applied)
    shown_count = len(adapter.shown)

    next_snapshot = _snapshot(content_bounds=OcrBounds(10, 8, 55, 26))
    surface.apply_view(next_snapshot, "다음 번역", _window())

    assert surface.isVisible()
    assert surface.snapshot == next_snapshot
    assert surface.translation == "다음 번역"
    assert surface.show_events == 1
    assert surface.hide_events == 0
    assert len(adapter.applied) == applied_count
    assert len(adapter.shown) == shown_count


def test_surface_owns_bgra_image_and_only_background_patch_is_opaque(qtbot) -> None:
    surface = InPlaceTranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(surface)

    surface.apply_view(_snapshot(), "조금 더 긴 한국어 번역문", _window())

    background = surface.background_image
    patch = surface.patch_image
    assert background.format() is QImage.Format.Format_ARGB32
    assert background.pixelColor(0, 0).getRgb() == (128, 64, 16, 255)
    assert patch.pixelColor(0, 0).alpha() == 0
    assert patch.pixelColor(8, 6).alpha() == 255
    assert patch.pixelColor(60, 35).alpha() == 0
    assert surface._text_rect.right() > 45

    returned_copy = surface.background_image
    returned_copy.fill(Qt.GlobalColor.transparent)
    assert surface.background_image.pixelColor(0, 0).alpha() == 255


def test_surface_paints_translation_as_plain_text_without_child_widgets(qtbot) -> None:
    surface = InPlaceTranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(surface)
    literal_translation = "<b>한국어 번역</b>"

    surface.apply_view(_snapshot(), literal_translation, _window())

    assert surface.translation == literal_translation
    assert surface.findChildren(QLabel) == []


def test_invalid_window_or_pixel_rect_clears_visible_surface(qtbot) -> None:
    surface = InPlaceTranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(surface)
    surface.apply_view(_snapshot(), "번역", _window())
    assert surface.isVisible()

    with pytest.raises(ValueError, match="restored"):
        surface.apply_view(_snapshot(), "번역", replace(_window(), minimized=True))
    assert surface.snapshot is None
    assert not surface.isVisible()

    surface.apply_view(_snapshot(), "번역", _window())
    outside = _snapshot(pixel_rect=PixelRect(300, 160, 80, 40))
    with pytest.raises(ValueError, match="fit inside"):
        surface.apply_view(outside, "번역", _window())
    assert surface.snapshot is None
    assert not surface.isVisible()


def test_clear_and_native_style_failure_fail_closed(qtbot) -> None:
    surface = InPlaceTranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(surface)
    surface.apply_view(_snapshot(), "번역", _window())

    surface.clear()

    assert surface.snapshot is None
    assert surface.translation == ""
    assert surface.background_image.isNull()
    assert surface.patch_image.isNull()
    assert not surface.isVisible()

    failing = InPlaceTranslationOverlayWindow(FailingStyleAdapter())
    qtbot.addWidget(failing)
    with pytest.raises(OSError, match="native style"):
        failing.apply_view(_snapshot(), "번역", _window())
    assert failing.snapshot is None
    assert not failing.isVisible()


def test_invalid_next_payload_clears_previous_surface(qtbot) -> None:
    surface = InPlaceTranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(surface)
    surface.apply_view(_snapshot(), "이전 번역", _window())

    with pytest.raises(ValueError, match="non-empty"):
        surface.apply_view(_snapshot(), "", _window())

    assert surface.snapshot is None
    assert not surface.isVisible()


def test_surface_hides_when_game_loses_foreground(qtbot) -> None:
    adapter = FakeStyleAdapter()
    surface = InPlaceTranslationOverlayWindow(adapter)
    qtbot.addWidget(surface)
    surface.apply_view(_snapshot(), "번역", _window())

    adapter.foreground = False

    qtbot.waitUntil(lambda: not surface.isVisible(), timeout=500)
    assert surface.snapshot is None
