from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QCheckBox, QFrame, QLabel

from game_translator.application.overlay import (
    OverlayTarget,
    OverlayTranslationCard,
    OverlayView,
)
from game_translator.domain.models import GameWindow, NormalizedRect, RelatedRelation
from game_translator.domain.overlay import OverlayMode, OverlaySettings
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    RelatedItem,
    Stage1Item,
    Stage2Detail,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.presentation.qt.translation_overlay import (
    TranslationOverlayWindow,
)


class FakeStyleAdapter:
    def __init__(self) -> None:
        self.applied: list[tuple[int, bool]] = []
        self.shown: list[int] = []

    def apply(self, window_id: int, *, click_through: bool) -> None:
        self.applied.append((window_id, click_through))

    def show_no_activate(self, window_id: int) -> None:
        self.shown.append(window_id)


def _view(
    mode: OverlayMode,
    *,
    translation: str = "<b>번역</b>",
    stage1_items: tuple[Stage1Item, ...] = (),
    stage2_details: tuple[Stage2Detail, ...] = (),
    marked_unknown_item_ids: frozenset[str] = frozenset(),
) -> OverlayView:
    correlation = TranslationCorrelation(
        request_id="request",
        capture_group_id="capture",
        session_id="session",
        stage=(
            TranslationStage.STAGE_2
            if stage2_details
            else TranslationStage.STAGE_1
        ),
        regions=(
            RegionSentenceCorrelation(
                "dialogue",
                "sentence",
                tuple(item.item_id for item in stage1_items),
            ),
        ),
    )
    settings = OverlaySettings(
        id=str(uuid4()),
        profile_id=str(uuid4()),
        mode=mode,
        rect=NormalizedRect(x=0.1, y=0.6, width=0.8, height=0.3),
        opacity=0.8,
    )
    return OverlayView(
        settings,
        OverlayTarget(
            settings.profile_id,
            datetime(2026, 8, 22, tzinfo=UTC),
            1,
            2,
            100,
            200,
            1000,
            600,
            96,
        ),
        (
            OverlayTranslationCard(
                correlation,
                "Dialogue",
                "Source",
                translation,
                stage1_items=stage1_items,
                stage2_details=stage2_details,
                marked_unknown_item_ids=marked_unknown_item_ids,
            ),
        ),
    )


def _window() -> GameWindow:
    return GameWindow(
        window_id=1,
        process_id=2,
        process_name="Game.exe",
        window_class="Game",
        title="Game",
        client_x=100,
        client_y=200,
        client_width=1000,
        client_height=600,
        minimized=False,
    )


def test_overlay_shows_without_activation_and_renders_model_text_plain(qtbot) -> None:
    adapter = FakeStyleAdapter()
    overlay = TranslationOverlayWindow(adapter)
    qtbot.addWidget(overlay)

    overlay.apply_view(_view(OverlayMode.VISIBLE), _window())

    assert overlay.isVisible()
    assert overlay.geometry().getRect() == (200, 560, 800, 180)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    labels = overlay.findChildren(QLabel)
    assert labels[-1].text() == "<b>번역</b>"
    assert all(label.textFormat() is Qt.TextFormat.PlainText for label in labels)
    assert adapter.applied[-1][1] is True
    assert adapter.shown


def test_reapplying_identical_view_and_window_is_a_complete_noop(qtbot) -> None:
    adapter = FakeStyleAdapter()
    overlay = TranslationOverlayWindow(adapter)
    qtbot.addWidget(overlay)
    view = _view(OverlayMode.VISIBLE)
    window = _window()

    overlay.apply_view(view, window)
    card = overlay.findChild(QFrame, "overlayCard-dialogue")
    assert card is not None
    applied_count = len(adapter.applied)
    shown_count = len(adapter.shown)
    geometry = overlay.geometry()

    overlay.apply_view(view, window)

    assert overlay.findChild(QFrame, "overlayCard-dialogue") is card
    assert overlay.geometry() == geometry
    assert len(adapter.applied) == applied_count
    assert len(adapter.shown) == shown_count


def test_geometry_only_refresh_preserves_card_widgets_and_native_state(qtbot) -> None:
    adapter = FakeStyleAdapter()
    overlay = TranslationOverlayWindow(adapter)
    qtbot.addWidget(overlay)
    view = _view(OverlayMode.VISIBLE)
    window = _window()
    overlay.apply_view(view, window)
    card = overlay.findChild(QFrame, "overlayCard-dialogue")
    assert card is not None
    applied_count = len(adapter.applied)
    shown_count = len(adapter.shown)
    moved_window = replace(window, client_x=150, client_y=260)
    moved_view = replace(
        view,
        target=replace(
            view.target,
            client_x=moved_window.client_x,
            client_y=moved_window.client_y,
        ),
    )

    overlay.apply_view(moved_view, moved_window)

    assert overlay.findChild(QFrame, "overlayCard-dialogue") is card
    assert overlay.geometry().getRect() == (250, 620, 800, 180)
    assert len(adapter.applied) == applied_count
    assert len(adapter.shown) == shown_count


def test_repeated_clear_is_a_noop_after_surface_is_empty(qtbot) -> None:
    adapter = FakeStyleAdapter()
    overlay = TranslationOverlayWindow(adapter)
    qtbot.addWidget(overlay)
    overlay.apply_view(_view(OverlayMode.VISIBLE), _window())
    overlay.clear()
    applied_count = len(adapter.applied)
    shown_count = len(adapter.shown)

    overlay.clear()

    assert overlay.view is None
    assert not overlay.isVisible()
    assert overlay._root.count() == 0
    assert len(adapter.applied) == applied_count
    assert len(adapter.shown) == shown_count


def test_overlay_card_uses_explicit_dark_surface_and_readable_text(qtbot) -> None:
    overlay = TranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(overlay)

    overlay.apply_view(_view(OverlayMode.VISIBLE), _window())

    card = overlay.findChild(QFrame, "overlayCard-dialogue")
    title = overlay.findChild(QLabel, "overlayRegionTitle")
    source = overlay.findChild(QLabel, "overlaySourceText")
    translation = overlay.findChild(QLabel, "overlayTranslationText")
    assert card is not None
    assert title is not None
    assert source is not None
    assert translation is not None
    assert card.testAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    assert card.palette().color(QPalette.ColorRole.Window).name() == "#1e293b"
    assert title.palette().color(QPalette.ColorRole.WindowText).name() == "#bfdbfe"
    assert source.palette().color(QPalette.ColorRole.WindowText).name() == "#cbd5e1"
    assert (
        translation.palette().color(QPalette.ColorRole.WindowText).name()
        == "#f8fafc"
    )
    assert all(
        label.textFormat() is Qt.TextFormat.PlainText
        for label in (title, source, translation)
    )


def test_overlay_interactive_mode_accepts_pointer_without_changing_window_contract(
    qtbot,
) -> None:
    adapter = FakeStyleAdapter()
    overlay = TranslationOverlayWindow(adapter)
    qtbot.addWidget(overlay)

    overlay.apply_view(_view(OverlayMode.INTERACTIVE), _window())

    assert overlay.isVisible()
    assert not overlay.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert adapter.applied[-1][1] is False
    assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus

    selected: list[str] = []
    overlay.card_selected.connect(selected.append)
    card = overlay.findChild(QFrame, "overlayCard-dialogue")
    assert card is not None
    qtbot.mouseClick(card, Qt.MouseButton.LeftButton)
    assert selected == ["dialogue"]


def test_hidden_overlay_discards_visible_surface(qtbot) -> None:
    overlay = TranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(overlay)
    overlay.apply_view(_view(OverlayMode.VISIBLE), _window())

    overlay.set_mode(OverlayMode.HIDDEN)

    assert not overlay.isVisible()


def test_overlay_hides_old_surface_when_target_window_is_stale(qtbot) -> None:
    overlay = TranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(overlay)
    view = _view(OverlayMode.VISIBLE)
    overlay.apply_view(view, _window())

    stale_window = replace(_window(), process_id=999)
    try:
        overlay.apply_view(view, stale_window)
    except ValueError as error:
        assert "target" in str(error)
    else:
        raise AssertionError("a stale target must be rejected")

    assert overlay.view is None
    assert not overlay.isVisible()


def test_editing_overlay_moves_inside_client_and_emits_normalized_settings(
    qtbot,
) -> None:
    overlay = TranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(overlay)
    overlay.apply_view(_view(OverlayMode.EDITING), _window())
    assert overlay.property("editingAffordance") is True
    assert overlay.hasMouseTracking()
    edited: list[OverlaySettings] = []
    overlay.settings_edited.connect(edited.append)

    start = QPoint(overlay.width() // 2, overlay.height() // 2)
    qtbot.mousePress(overlay, Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(overlay, pos=start + QPoint(50, 10))
    qtbot.mouseRelease(overlay, Qt.MouseButton.LeftButton, pos=start + QPoint(50, 10))

    assert overlay.geometry().x() == 250
    assert overlay.geometry().y() == 570
    assert len(edited) == 1
    assert edited[0].rect.x == 0.15
    assert edited[0].rect.y == 370 / 600
    assert not edited[0].locked

    overlay.set_mode(OverlayMode.VISIBLE)
    assert overlay.property("editingAffordance") is False


def test_overlay_progressively_renders_learning_detail_with_related_items_collapsed(
    qtbot,
) -> None:
    item = Stage1Item(
        "private-item-id",
        LearningItemKind.WORD,
        "lantern",
        "등불",
    )
    related = RelatedItem(
        "lamp",
        "램프",
        RelatedRelation.NEAR_SYNONYM,
        "보다 일반적인 조명을 뜻한다.",
    )
    detail = Stage2Detail(
        item.item_id,
        item.surface_text,
        "휴대하는 등불을 뜻한다.",
        (related,),
    )
    overlay = TranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(overlay)

    overlay.apply_view(
        _view(OverlayMode.VISIBLE, stage1_items=(item,)),
        _window(),
    )
    stage1_text = "\n".join(
        widget.text()
        for widget in (
            *overlay.findChildren(QLabel),
            *overlay.findChildren(QCheckBox),
        )
    )
    assert "lantern · 등불" in stage1_text
    assert detail.explanation not in stage1_text

    overlay.apply_view(
        _view(
            OverlayMode.VISIBLE,
            stage1_items=(item,),
            stage2_details=(detail,),
        ),
        _window(),
    )
    labels = overlay.findChildren(QLabel)
    stage2_text = "\n".join(label.text() for label in labels)
    assert detail.explanation in stage2_text
    assert "관련 표현 1개" in stage2_text
    assert item.item_id not in stage2_text
    assert related.surface_text not in stage2_text
    assert related.meaning not in stage2_text
    assert related.difference not in stage2_text
    assert all(label.textFormat() is Qt.TextFormat.PlainText for label in labels)


def test_interactive_learning_checkbox_uses_plain_text_and_internal_correlation(
    qtbot,
) -> None:
    item = Stage1Item(
        "private-item-id",
        LearningItemKind.WORD,
        "<b>lantern</b>",
        "등불",
    )
    view = _view(
        OverlayMode.INTERACTIVE,
        stage1_items=(item,),
        marked_unknown_item_ids=frozenset((item.item_id,)),
    )
    overlay = TranslationOverlayWindow(FakeStyleAdapter())
    qtbot.addWidget(overlay)
    toggled: list[tuple[object, str, str, bool]] = []
    overlay.learning_item_toggled.connect(
        lambda correlation, region_id, item_id, checked: toggled.append(
            (correlation, region_id, item_id, checked)
        )
    )

    overlay.apply_view(view, _window())
    checkbox = overlay.findChild(QCheckBox, "learningItemCheck")
    assert checkbox is not None
    assert checkbox.text() == "<b>lantern</b> · 등불"
    assert item.item_id not in checkbox.text()
    assert checkbox.isChecked()

    checkbox.click()

    assert toggled == [
        (view.cards[0].correlation, "dialogue", item.item_id, False)
    ]
