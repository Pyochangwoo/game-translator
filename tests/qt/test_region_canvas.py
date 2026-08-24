from uuid import uuid4

import pytest
from PySide6.QtCore import QPoint, Qt

from game_translator.domain.models import CapturedFrame, NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import OcrRegion
from game_translator.presentation.qt.region_canvas import RegionCanvas


def _frame(*, width: int = 400, height: int = 200) -> CapturedFrame:
    return CapturedFrame(
        width=width,
        height=height,
        stride=width * 4,
        data=b"\x20\x50\x80\xff" * (width * height),
        capture_ms=1.0,
    )


def _region(rect: NormalizedRect) -> OcrRegion:
    return OcrRegion(
        id=str(uuid4()),
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=rect,
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def test_canvas_maps_regions_inside_the_actual_letterboxed_image(qtbot) -> None:
    canvas = RegionCanvas()
    qtbot.addWidget(canvas)
    canvas.resize(600, 600)
    canvas.set_frame(_frame())
    canvas.show()

    image_rect = canvas.image_display_rect()
    assert image_rect.left() == pytest.approx(0)
    assert image_rect.top() == pytest.approx(150)
    assert image_rect.width() == pytest.approx(600)
    assert image_rect.height() == pytest.approx(300)

    normalized = NormalizedRect(x=0.25, y=0.2, width=0.5, height=0.4)
    view_rect = canvas.normalized_to_view(normalized)
    assert view_rect.left() == pytest.approx(150)
    assert view_rect.top() == pytest.approx(210)
    assert view_rect.width() == pytest.approx(300)
    assert view_rect.height() == pytest.approx(120)

    round_trip = canvas.view_to_normalized(view_rect)
    assert round_trip.x == pytest.approx(normalized.x)
    assert round_trip.y == pytest.approx(normalized.y)
    assert round_trip.width == pytest.approx(normalized.width)
    assert round_trip.height == pytest.approx(normalized.height)


def test_canvas_drag_and_resize_emit_clamped_normalized_rects(qtbot) -> None:
    canvas = RegionCanvas()
    qtbot.addWidget(canvas)
    canvas.resize(600, 600)
    canvas.set_frame(_frame())
    region = _region(NormalizedRect(x=0.2, y=0.2, width=0.2, height=0.2))
    canvas.set_regions((region,), default_region_id=region.id)
    canvas.set_selected_region(region.id)
    canvas.show()

    with qtbot.waitSignal(canvas.selected_rect_changed) as moved:
        qtbot.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(180, 240),
        )
        qtbot.mouseMove(canvas, QPoint(590, 440))
        qtbot.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(590, 440),
        )
    moved_rect = moved.args[0]
    assert isinstance(moved_rect, NormalizedRect)
    assert moved_rect.x == pytest.approx(0.8)
    assert moved_rect.y == pytest.approx(0.8)
    assert moved_rect.x + moved_rect.width <= 1
    assert moved_rect.y + moved_rect.height <= 1

    reset = _region(NormalizedRect(x=0.2, y=0.2, width=0.2, height=0.2))
    canvas.set_regions((reset,), default_region_id=reset.id)
    canvas.set_selected_region(reset.id)
    with qtbot.waitSignal(canvas.selected_rect_changed) as resized:
        qtbot.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(240, 270),
        )
        qtbot.mouseMove(canvas, QPoint(590, 445))
        qtbot.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(590, 445),
        )
    resized_rect = resized.args[0]
    assert isinstance(resized_rect, NormalizedRect)
    assert resized_rect.x == pytest.approx(0.2)
    assert resized_rect.y == pytest.approx(0.2)
    assert resized_rect.width > 0.2
    assert resized_rect.height > 0.2
    assert resized_rect.x + resized_rect.width <= 1
    assert resized_rect.y + resized_rect.height <= 1


def test_canvas_resizes_selected_region_by_dragging_its_border(qtbot) -> None:
    canvas = RegionCanvas()
    qtbot.addWidget(canvas)
    canvas.resize(600, 600)
    canvas.set_frame(_frame())
    region = _region(NormalizedRect(x=0.2, y=0.2, width=0.4, height=0.4))
    canvas.set_regions((region,), default_region_id=region.id)
    canvas.set_selected_region(region.id)
    canvas.show()

    # The right border between the corner and midpoint handles is draggable.
    with qtbot.waitSignal(canvas.selected_rect_changed) as resized:
        qtbot.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(360, 246),
        )
        qtbot.mouseMove(canvas, QPoint(480, 246))
        qtbot.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(480, 246),
        )

    resized_rect = resized.args[0]
    assert resized_rect.x == pytest.approx(0.2)
    assert resized_rect.y == pytest.approx(0.2)
    assert resized_rect.width == pytest.approx(0.6)
    assert resized_rect.height == pytest.approx(0.4)


def test_canvas_edge_handle_remains_draggable_inside_image(qtbot) -> None:
    canvas = RegionCanvas()
    qtbot.addWidget(canvas)
    canvas.resize(600, 600)
    canvas.set_frame(_frame())
    region = _region(NormalizedRect(x=0.0, y=0.0, width=1.0, height=1.0))
    canvas.set_regions((region,), default_region_id=region.id)
    canvas.set_selected_region(region.id)
    canvas.show()

    # The right handle is painted fully inside the letterboxed image at x=593.
    with qtbot.waitSignal(canvas.selected_rect_changed) as resized:
        qtbot.mousePress(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(593, 300),
        )
        qtbot.mouseMove(canvas, QPoint(500, 300))
        qtbot.mouseRelease(
            canvas,
            Qt.MouseButton.LeftButton,
            pos=QPoint(500, 300),
        )

    resized_rect = resized.args[0]
    assert resized_rect.x == pytest.approx(0.0)
    assert resized_rect.width < 1.0
