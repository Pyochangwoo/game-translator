from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from PySide6.QtCore import Qt

from game_translator.application.hotkeys import (
    HotkeyConfiguration,
    resolve_effective_hotkeys,
)
from game_translator.domain.hotkey import HotkeyAction, HotkeyBinding, HotkeyChord
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.presentation.qt.hotkey_settings_dialog import (
    HotkeySettingsDialog,
    HotkeySettingsSaveRequest,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEFAULT_REGION_ID = "22222222-2222-4222-8222-222222222222"
CHOICE_REGION_ID = "33333333-3333-4333-8333-333333333333"
DISABLED_REGION_ID = "33333333-3333-4333-8333-333333333334"
FOREIGN_REGION_ID = "77777777-7777-4777-8777-777777777777"
NEW_BINDING_ID = "99999999-9999-4999-8999-999999999999"


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    default = OcrRegion(
        id=DEFAULT_REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 0.5),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    choice = replace(
        default,
        id=CHOICE_REGION_ID,
        name="Choice",
        region_type=RegionType.CHOICE,
        rect=NormalizedRect(0, 0.5, 1, 0.5),
        is_additional_target=True,
    )
    disabled = replace(
        choice,
        id=DISABLED_REGION_ID,
        name="Disabled",
        enabled=False,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id="44444444-4444-4444-8444-444444444444",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "GameClass", r"\AGame\Z"),
        default_region_id=DEFAULT_REGION_ID,
        regions=(default, choice, disabled),
        created_at=now,
        updated_at=now,
    )


def _binding(
    binding_id: str,
    action: HotkeyAction,
    chord: HotkeyChord,
    *,
    profile_id: str | None = None,
    region_id: str | None = None,
    enabled: bool = True,
) -> HotkeyBinding:
    return HotkeyBinding(
        id=binding_id,
        game_profile_id=profile_id,
        region_id=region_id,
        action=action,
        chord=chord,
        enabled=enabled,
    )


def _configuration(
    *,
    profile: GameProfile | None = None,
    include_profile_override: bool = True,
    include_direct: bool = True,
) -> HotkeyConfiguration:
    global_bindings = (
        _binding(
            "50000000-0000-4000-8000-000000000001",
            HotkeyAction.TRANSLATE_DEFAULT,
            HotkeyChord("D", ctrl=True),
        ),
        _binding(
            "50000000-0000-4000-8000-000000000002",
            HotkeyAction.RESET_CONTEXT,
            HotkeyChord("C", ctrl=True),
        ),
    )
    profile_bindings: tuple[HotkeyBinding, ...] = ()
    if profile is not None:
        direct = _binding(
            "60000000-0000-4000-8000-000000000002",
            HotkeyAction.TRANSLATE_REGION,
            HotkeyChord("R", ctrl=True),
            profile_id=profile.id,
            region_id=CHOICE_REGION_ID,
        )
        if include_direct:
            profile_bindings = (direct,)
        if include_profile_override:
            profile_bindings = (
                _binding(
                    "60000000-0000-4000-8000-000000000001",
                    HotkeyAction.TRANSLATE_DEFAULT,
                    HotkeyChord("T", alt=True),
                    profile_id=profile.id,
                ),
                *profile_bindings,
            )
    return HotkeyConfiguration(
        global_bindings,
        profile_bindings,
        resolve_effective_hotkeys(global_bindings, profile, profile_bindings),
    )


def _row_for(
    dialog: HotkeySettingsDialog,
    action: HotkeyAction,
    region_id: str | None = None,
) -> int:
    for row in range(dialog.binding_table.rowCount()):
        item = dialog.binding_table.item(row, 0)
        if (
            item.data(Qt.ItemDataRole.UserRole) == action.value
            and item.data(Qt.ItemDataRole.UserRole + 1) == region_id
        ):
            return row
    raise AssertionError("hotkey action row not found")


def _select(
    dialog: HotkeySettingsDialog,
    action: HotkeyAction,
    region_id: str | None = None,
) -> None:
    row = _row_for(dialog, action, region_id)
    dialog.binding_table.setCurrentCell(row, 0)
    dialog.binding_table.selectRow(row)


def _profile_scope(dialog: HotkeySettingsDialog) -> None:
    index = dialog.scope_combo.findText("현재 창 Profile")
    assert index >= 0
    dialog.scope_combo.setCurrentIndex(index)


def test_dialog_shows_global_profile_effective_and_editable_region(qtbot) -> None:
    profile = _profile()
    dialog = HotkeySettingsDialog(id_factory=lambda: NEW_BINDING_ID)
    qtbot.addWidget(dialog)
    dialog.load_configuration(_configuration(profile=profile), profile)

    default_row = _row_for(dialog, HotkeyAction.TRANSLATE_DEFAULT)
    assert [
        dialog.binding_table.horizontalHeaderItem(column).text()
        for column in range(dialog.binding_table.columnCount())
    ] == ["동작", "전체 창", "현재 창", "실제 사용"]
    assert dialog.binding_table.item(default_row, 1).text() == "Ctrl+D"
    assert dialog.binding_table.item(default_row, 2).text() == "Alt+T"
    assert dialog.binding_table.item(default_row, 3).text() == "Alt+T · 현재 창"
    global_row = _row_for(dialog, HotkeyAction.RESET_CONTEXT)
    assert dialog.binding_table.item(global_row, 3).text() == "Ctrl+C · 전체 창"

    _profile_scope(dialog)
    _select(dialog, HotkeyAction.TRANSLATE_REGION, CHOICE_REGION_ID)
    assert dialog.selected_action_label.text() == "Choice 영역 번역"
    assert dialog.capture_button.isEnabled() is True
    assert dialog.override_checkbox.isEnabled() is False
    assert dialog.enabled_checkbox.isEnabled() is True
    assert dialog.remove_direct_button.isEnabled() is True


def test_key_press_capture_emits_immutable_global_scope_request(qtbot) -> None:
    dialog = HotkeySettingsDialog(id_factory=lambda: NEW_BINDING_ID)
    qtbot.addWidget(dialog)
    dialog.load_configuration(_configuration())
    _select(dialog, HotkeyAction.TRANSLATE_DEFAULT)

    qtbot.mouseClick(dialog.capture_button, Qt.MouseButton.LeftButton)
    qtbot.keyClick(
        dialog,
        Qt.Key.Key_Y,
        modifier=(
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
        ),
    )

    request = dialog.build_save_request()
    updated = next(
        binding
        for binding in request.bindings
        if binding.action is HotkeyAction.TRANSLATE_DEFAULT
    )
    assert request.scope_id is None
    assert updated.chord == HotkeyChord("Y", ctrl=True, shift=True)
    assert dialog.chord_label.text() == "Ctrl+Shift+Y"

    emitted: list[HotkeySettingsSaveRequest] = []
    dialog.save_requested.connect(emitted.append)
    qtbot.mouseClick(dialog.save_button, Qt.MouseButton.LeftButton)
    assert emitted == [request]


def test_profile_disabled_override_preserves_direct_region_binding(qtbot) -> None:
    profile = _profile()
    configuration = _configuration(
        profile=profile,
        include_profile_override=False,
    )
    dialog = HotkeySettingsDialog(id_factory=lambda: NEW_BINDING_ID)
    qtbot.addWidget(dialog)
    dialog.load_configuration(configuration, profile)
    _profile_scope(dialog)
    _select(dialog, HotkeyAction.RESET_CONTEXT)

    qtbot.mouseClick(dialog.override_checkbox, Qt.MouseButton.LeftButton)
    assert dialog.override_checkbox.isChecked() is True
    qtbot.mouseClick(dialog.enabled_checkbox, Qt.MouseButton.LeftButton)

    request = dialog.build_save_request()
    assert request.scope_id == profile.id
    disabled = next(
        binding
        for binding in request.bindings
        if binding.action is HotkeyAction.RESET_CONTEXT
    )
    direct = next(
        binding
        for binding in request.bindings
        if binding.action is HotkeyAction.TRANSLATE_REGION
    )
    assert disabled.enabled is False
    assert disabled.chord == HotkeyChord("C", ctrl=True)
    assert disabled.id == NEW_BINDING_ID
    assert direct == configuration.profile_bindings[-1]


def test_conflicting_capture_is_rejected_before_save(qtbot) -> None:
    dialog = HotkeySettingsDialog(id_factory=lambda: NEW_BINDING_ID)
    qtbot.addWidget(dialog)
    dialog.load_configuration(_configuration())
    _select(dialog, HotkeyAction.TRANSLATE_DEFAULT)
    qtbot.mouseClick(dialog.capture_button, Qt.MouseButton.LeftButton)
    qtbot.keyClick(
        dialog,
        Qt.Key.Key_C,
        modifier=Qt.KeyboardModifier.ControlModifier,
    )

    assert "중복" in dialog.status_label.text()
    emitted: list[HotkeySettingsSaveRequest] = []
    dialog.save_requested.connect(emitted.append)
    qtbot.mouseClick(dialog.save_button, Qt.MouseButton.LeftButton)

    assert emitted == []
    assert "중복" in dialog.status_label.text()


def test_profile_scope_creates_and_removes_direct_region_binding(qtbot) -> None:
    profile = _profile()
    configuration = _configuration(
        profile=profile,
        include_profile_override=False,
        include_direct=False,
    )
    dialog = HotkeySettingsDialog(id_factory=lambda: NEW_BINDING_ID)
    qtbot.addWidget(dialog)
    dialog.load_configuration(configuration, profile)
    _profile_scope(dialog)

    assert dialog.direct_region_combo.findData(DISABLED_REGION_ID) == -1
    assert dialog.direct_region_combo.findData(FOREIGN_REGION_ID) == -1
    choice_index = dialog.direct_region_combo.findData(CHOICE_REGION_ID)
    assert choice_index >= 0
    dialog.direct_region_combo.setCurrentIndex(choice_index)

    qtbot.mouseClick(dialog.add_direct_button, Qt.MouseButton.LeftButton)
    qtbot.keyClick(
        dialog,
        Qt.Key.Key_G,
        modifier=Qt.KeyboardModifier.ControlModifier,
    )

    created_request = dialog.build_save_request()
    created = next(
        binding
        for binding in created_request.bindings
        if binding.action is HotkeyAction.TRANSLATE_REGION
    )
    assert created.game_profile_id == profile.id
    assert created.region_id == CHOICE_REGION_ID
    assert created.chord == HotkeyChord("G", ctrl=True)
    assert created.enabled is True

    _select(dialog, HotkeyAction.TRANSLATE_REGION, CHOICE_REGION_ID)
    qtbot.mouseClick(dialog.remove_direct_button, Qt.MouseButton.LeftButton)

    removed_request = dialog.build_save_request()
    assert all(
        binding.action is not HotkeyAction.TRANSLATE_REGION
        for binding in removed_request.bindings
    )
