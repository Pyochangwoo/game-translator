import pytest
from PySide6.QtCore import QPoint, Qt

from game_translator.domain.models import GameWindow, NormalizedRect
from game_translator.presentation.qt.screen_region_editor import (
    ScreenRegionEditorOverlay,
)


def _window() -> GameWindow:
    return GameWindow(
        window_id=101,
        process_id=202,
        process_name="game.exe",
        window_class="GameWindow",
        title="Game",
        client_x=20,
        client_y=30,
        client_width=400,
        client_height=200,
        minimized=False,
    )


def test_editor_moves_resizes_and_confirms_normalized_region(qtbot) -> None:
    editor = ScreenRegionEditorOverlay()
    qtbot.addWidget(editor)
    target = _window()
    editor.open_for(target, NormalizedRect(0.2, 0.2, 0.4, 0.4))
    assert editor.geometry().getRect() == (20, 30, 400, 200)
    assert editor.matches(target)

    qtbot.mousePress(editor, Qt.MouseButton.LeftButton, pos=QPoint(120, 80))
    qtbot.mouseMove(editor, QPoint(180, 100))
    qtbot.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=QPoint(180, 100))
    moved = editor.selected_rect
    assert moved is not None
    assert moved.x == pytest.approx(0.35)
    assert moved.y == pytest.approx(0.3)

    right = QPoint(
        round((moved.x + moved.width) * 400),
        round((moved.y + moved.height / 2) * 200),
    )
    qtbot.mousePress(editor, Qt.MouseButton.LeftButton, pos=right)
    qtbot.mouseMove(editor, QPoint(390, right.y()))
    qtbot.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=QPoint(390, right.y()))
    resized = editor.selected_rect
    assert resized is not None
    assert resized.width > moved.width
    assert resized.x + resized.width <= 1

    with qtbot.waitSignal(editor.confirmed) as signal:
        qtbot.keyClick(editor, Qt.Key.Key_Return)
    confirmed = signal.args[0]
    assert confirmed == resized
    assert not editor.isVisible()
    assert editor.target is None


def test_editor_draws_new_region_and_escape_discards_it(qtbot) -> None:
    editor = ScreenRegionEditorOverlay()
    qtbot.addWidget(editor)
    editor.open_for(_window(), NormalizedRect(0.1, 0.1, 0.2, 0.2))

    qtbot.mousePress(editor, Qt.MouseButton.LeftButton, pos=QPoint(260, 120))
    qtbot.mouseMove(editor, QPoint(390, 190))
    qtbot.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=QPoint(390, 190))
    drawn = editor.selected_rect
    assert drawn is not None
    assert drawn.x == pytest.approx(0.65)
    assert drawn.y == pytest.approx(0.6)

    with qtbot.waitSignal(editor.cancelled):
        qtbot.keyClick(editor, Qt.Key.Key_Escape)
    assert editor.selected_rect is None
    assert editor.target is None


def test_editor_edge_handles_remain_draggable_inside_overlay(qtbot) -> None:
    editor = ScreenRegionEditorOverlay()
    qtbot.addWidget(editor)
    editor.open_for(_window(), NormalizedRect(0.0, 0.0, 1.0, 1.0))

    # A full-client ROI keeps its right handle inside the overlay at x=392.
    qtbot.mousePress(editor, Qt.MouseButton.LeftButton, pos=QPoint(392, 100))
    qtbot.mouseMove(editor, QPoint(320, 100))
    qtbot.mouseRelease(editor, Qt.MouseButton.LeftButton, pos=QPoint(320, 100))

    resized = editor.selected_rect
    assert resized is not None
    assert resized.x == pytest.approx(0.0)
    assert resized.width < 1.0
