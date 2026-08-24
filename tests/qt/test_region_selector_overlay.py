from datetime import UTC, datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from game_translator.application.region_selector import (
    ShortcutHelpEntry,
    build_region_selector_snapshot,
)
from game_translator.application.selector_input import RegionSelectorInput
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.presentation.qt.region_selector_overlay import (
    RegionSelectorInputController,
    RegionSelectorOverlay,
    ShortcutHelpOverlay,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
DEFAULT_ID = "33333333-3333-4333-8333-333333333333"


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id=DEFAULT_ID,
        name="<b>Dialogue</b>",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.2, 0.6, 0.3),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game", "Game"),
        default_region_id=DEFAULT_ID,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def test_selector_number_emits_region_and_closes(qtbot) -> None:
    overlay = RegionSelectorOverlay()
    qtbot.addWidget(overlay)
    selected: list[str] = []
    events: list[str] = []
    overlay.region_selected.connect(
        lambda region_id: (selected.append(region_id), events.append("selected"))
    )
    overlay.dismissed.connect(lambda: events.append("dismissed"))
    overlay.show_snapshot(build_region_selector_snapshot(_profile()))

    qtbot.keyClick(overlay, Qt.Key.Key_1)

    assert selected == [DEFAULT_ID]
    assert events == ["selected", "dismissed"]
    assert not overlay.isVisible()
    assert overlay.snapshot is None
    assert not overlay.choose_number(1)
    assert selected == [DEFAULT_ID]


def test_selector_shift_and_control_emit_registry_actions(qtbot) -> None:
    overlay = RegionSelectorOverlay()
    qtbot.addWidget(overlay)
    actions: list[str] = []
    events: list[str] = []
    overlay.action_requested.connect(
        lambda action: (actions.append(action), events.append("action"))
    )
    overlay.dismissed.connect(lambda: events.append("dismissed"))

    overlay.show_snapshot(build_region_selector_snapshot(_profile()))
    qtbot.keyClick(overlay, Qt.Key.Key_Shift)
    overlay.show_snapshot(build_region_selector_snapshot(_profile()))
    qtbot.keyClick(overlay, Qt.Key.Key_Control)

    assert actions == [
        "TRANSLATE_DEFAULT",
        "TRANSLATE_DEFAULT_AND_ADDITIONAL",
    ]
    assert events == ["action", "dismissed", "action", "dismissed"]


def test_selector_and_help_render_dynamic_content_as_plain_text(qtbot) -> None:
    selector = RegionSelectorOverlay()
    help_overlay = ShortcutHelpOverlay()
    qtbot.addWidget(selector)
    qtbot.addWidget(help_overlay)

    selector.show_snapshot(
        build_region_selector_snapshot(_profile()),
        (ShortcutHelpEntry("ACTION", "<b>Action</b>", "Ctrl+Shift+T"),),
    )
    help_overlay.show_entries(
        (ShortcutHelpEntry("ACTION", "<b>Action</b>", "Ctrl+Shift+T"),)
    )

    labels = selector.findChildren(QLabel) + help_overlay.findChildren(QLabel)
    assert any(label.text() == "1  <b>Dialogue</b> · 기본" for label in labels)
    assert any(label.text() == "현재 단축키" for label in labels)
    assert any(label.text() == "Ctrl+Shift+T  ·  <b>Action</b>" for label in labels)
    assert all(label.textFormat() is Qt.TextFormat.PlainText for label in labels)


class FakeInputSource:
    def __init__(self) -> None:
        self.handler = None
        self.activation_handlers = []
        self.closed = False

    def start(self) -> None:
        return None

    def activate(self, handler) -> None:
        assert self.handler is None
        self.handler = handler
        self.activation_handlers.append(handler)

    def deactivate(self) -> None:
        self.handler = None

    def close(self) -> None:
        self.closed = True
        self.deactivate()

    def emit(self, value: RegionSelectorInput) -> None:
        handler = self.handler
        assert handler is not None
        handler(value)


class FakeStyleAdapter:
    def __init__(self) -> None:
        self.applied: list[tuple[int, bool]] = []
        self.shown: list[int] = []

    def apply(self, window_id: int, *, click_through: bool) -> None:
        self.applied.append((window_id, click_through))

    def show_no_activate(self, window_id: int) -> None:
        self.shown.append(window_id)


class FailingStyleAdapter:
    def apply(self, _window_id: int, *, click_through: bool) -> None:
        assert click_through
        raise OSError("injected native style failure")

    def show_no_activate(self, _window_id: int) -> None:
        raise AssertionError("show must not follow a failed style apply")


def test_selector_and_help_are_native_click_through_no_activate_surfaces(
    qtbot,
) -> None:
    adapter = FakeStyleAdapter()
    selector = RegionSelectorOverlay(adapter)
    help_overlay = ShortcutHelpOverlay(adapter)
    qtbot.addWidget(selector)
    qtbot.addWidget(help_overlay)

    selector.show_snapshot(build_region_selector_snapshot(_profile()))
    help_overlay.show_entries(
        (ShortcutHelpEntry("ACTION", "Action", "Ctrl+Shift+T"),)
    )

    assert selector.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert help_overlay.testAttribute(
        Qt.WidgetAttribute.WA_TransparentForMouseEvents
    )
    assert all(click_through for _window_id, click_through in adapter.applied)
    assert len(adapter.applied) == 2
    assert adapter.shown == [window_id for window_id, _value in adapter.applied]


def test_selector_native_style_failure_clears_snapshot_and_input(qtbot) -> None:
    overlay = RegionSelectorOverlay(FailingStyleAdapter())
    qtbot.addWidget(overlay)
    source = FakeInputSource()
    controller = RegionSelectorInputController(overlay, source)  # type: ignore[arg-type]

    with pytest.raises(OSError, match="native style failure"):
        controller.show(build_region_selector_snapshot(_profile()), ())

    assert overlay.snapshot is None
    assert not overlay.isVisible()
    assert source.handler is None
    controller.close()


def test_native_selector_input_is_queued_to_qt_and_consumed_once(qtbot) -> None:
    overlay = RegionSelectorOverlay()
    qtbot.addWidget(overlay)
    source = FakeInputSource()
    controller = RegionSelectorInputController(overlay, source)  # type: ignore[arg-type]
    selected: list[str] = []
    overlay.region_selected.connect(selected.append)

    controller.show(build_region_selector_snapshot(_profile()), ())
    source.emit(RegionSelectorInput.NUMBER_1)

    qtbot.waitUntil(lambda: selected == [DEFAULT_ID])
    assert overlay.snapshot is None
    assert source.handler is None
    controller.close()
    assert source.closed


def test_stale_queued_input_cannot_select_a_reopened_snapshot(qtbot) -> None:
    overlay = RegionSelectorOverlay()
    qtbot.addWidget(overlay)
    source = FakeInputSource()
    controller = RegionSelectorInputController(overlay, source)  # type: ignore[arg-type]
    selected: list[str] = []
    overlay.region_selected.connect(selected.append)

    snapshot = build_region_selector_snapshot(_profile())
    controller.show(snapshot, ())
    stale_handler = source.activation_handlers[-1]
    controller.show(snapshot, ())

    stale_handler(RegionSelectorInput.NUMBER_1)
    qtbot.wait(25)
    assert selected == []
    assert overlay.snapshot is snapshot

    source.emit(RegionSelectorInput.NUMBER_1)
    qtbot.waitUntil(lambda: selected == [DEFAULT_ID])
    controller.close()


def test_escape_invalidates_late_input_and_detach_leaves_source_for_separate_close(
    qtbot,
) -> None:
    overlay = RegionSelectorOverlay()
    qtbot.addWidget(overlay)
    source = FakeInputSource()
    controller = RegionSelectorInputController(overlay, source)  # type: ignore[arg-type]
    selected: list[str] = []
    overlay.region_selected.connect(selected.append)

    controller.show(build_region_selector_snapshot(_profile()), ())
    escaped_handler = source.activation_handlers[-1]
    escaped_handler(RegionSelectorInput.ESCAPE)
    qtbot.waitUntil(lambda: overlay.snapshot is None)

    escaped_handler(RegionSelectorInput.NUMBER_1)
    qtbot.wait(25)
    assert selected == []
    assert source.handler is None

    controller.show(build_region_selector_snapshot(_profile()), ())
    detached_handler = source.activation_handlers[-1]
    controller.detach()
    assert not source.closed
    assert source.handler is None
    assert overlay.snapshot is None

    detached_handler(RegionSelectorInput.NUMBER_1)
    qtbot.wait(25)
    assert selected == []

    controller.close_input_source()
    controller.close_input_source()
    assert source.closed
