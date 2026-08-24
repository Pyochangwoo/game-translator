from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from game_translator.application.hotkeys import (
    HOTKEY_ACTION_LABELS,
    HotkeyChordConflictError,
    HotkeyConfiguration,
    HotkeyRegistryError,
    resolve_effective_hotkeys,
    validate_hotkey_scope,
)
from game_translator.domain.hotkey import HotkeyAction, HotkeyBinding, HotkeyChord
from game_translator.domain.profile import GameProfile

_GLOBAL_SCOPE = "GLOBAL"
_PROFILE_SCOPE = "PROFILE"
_REGULAR_ACTIONS = tuple(
    action for action in HotkeyAction if action is not HotkeyAction.TRANSLATE_REGION
)

_KEY_NAMES = {
    **{getattr(Qt.Key, f"Key_{letter}"): letter for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    **{getattr(Qt.Key, f"Key_{number}"): number for number in "0123456789"},
    **{
        getattr(Qt.Key, f"Key_F{number}"): f"F{number}"
        for number in range(1, 25)
        if number != 12
    },
    Qt.Key.Key_Backspace: "BACKSPACE",
    Qt.Key.Key_Tab: "TAB",
    Qt.Key.Key_Return: "ENTER",
    Qt.Key.Key_Enter: "ENTER",
    Qt.Key.Key_Pause: "PAUSE",
    Qt.Key.Key_CapsLock: "CAPS_LOCK",
    Qt.Key.Key_Escape: "ESCAPE",
    Qt.Key.Key_Space: "SPACE",
    Qt.Key.Key_PageUp: "PAGE_UP",
    Qt.Key.Key_PageDown: "PAGE_DOWN",
    Qt.Key.Key_End: "END",
    Qt.Key.Key_Home: "HOME",
    Qt.Key.Key_Left: "LEFT",
    Qt.Key.Key_Up: "UP",
    Qt.Key.Key_Right: "RIGHT",
    Qt.Key.Key_Down: "DOWN",
    Qt.Key.Key_Insert: "INSERT",
    Qt.Key.Key_Delete: "DELETE",
    Qt.Key.Key_NumLock: "NUM_LOCK",
    Qt.Key.Key_ScrollLock: "SCROLL_LOCK",
}


@dataclass(frozen=True, slots=True)
class HotkeySettingsSaveRequest:
    scope_id: str | None
    bindings: tuple[HotkeyBinding, ...]

    def __post_init__(self) -> None:
        validate_hotkey_scope(self.scope_id, self.bindings)


class HotkeySettingsDialog(QDialog):
    """Edit one hotkey scope while previewing the complete effective registry."""

    save_requested = Signal(object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        id_factory: Callable[[], object] = uuid4,
    ) -> None:
        super().__init__(parent)
        if not callable(id_factory):
            raise TypeError("id_factory must be callable.")
        self._id_factory = id_factory
        self._configuration: HotkeyConfiguration | None = None
        self._profile: GameProfile | None = None
        self._global_bindings: list[HotkeyBinding] = []
        self._profile_bindings: list[HotkeyBinding] = []
        self._syncing = False
        self._capturing = False
        self._pending_direct_region_id: str | None = None

        self.setObjectName("hotkeySettingsDialog")
        self.setWindowTitle("단축키 설정")
        self.resize(850, 560)

        root = QVBoxLayout(self)
        intro = QLabel(
            "창별 설정은 전체 창 단축키를 덮어씁니다. 실제 사용 열에서 최종 결과를 확인하세요.",
            self,
        )
        intro.setWordWrap(True)
        root.addWidget(intro)

        self.binding_table = QTableWidget(0, 4, self)
        self.binding_table.setObjectName("hotkeyBindingTable")
        self.binding_table.setHorizontalHeaderLabels(
            ("동작", "전체 창", "현재 창", "실제 사용")
        )
        self.binding_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.binding_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.binding_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self.binding_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.binding_table, 1)

        editor = QVBoxLayout()
        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("수정 범위", self))
        self.scope_combo = QComboBox(self)
        self.scope_combo.setObjectName("hotkeyScopeCombo")
        self.scope_combo.addItem("전체 창", _GLOBAL_SCOPE)
        scope_row.addWidget(self.scope_combo)
        scope_row.addStretch(1)
        editor.addLayout(scope_row)

        direct_region_row = QHBoxLayout()
        direct_region_row.addWidget(QLabel("영역 직접 단축키", self))
        self.direct_region_combo = QComboBox(self)
        self.direct_region_combo.setObjectName("directHotkeyRegionCombo")
        direct_region_row.addWidget(self.direct_region_combo)
        self.add_direct_button = QPushButton("추가", self)
        self.add_direct_button.setObjectName("addDirectRegionHotkeyButton")
        direct_region_row.addWidget(self.add_direct_button)
        self.remove_direct_button = QPushButton("선택 항목 삭제", self)
        self.remove_direct_button.setObjectName("removeDirectRegionHotkeyButton")
        direct_region_row.addWidget(self.remove_direct_button)
        direct_region_row.addStretch(1)
        editor.addLayout(direct_region_row)

        self.selected_action_label = QLabel("동작을 선택하세요.", self)
        self.selected_action_label.setObjectName("selectedHotkeyActionLabel")
        editor.addWidget(self.selected_action_label)

        option_row = QHBoxLayout()
        self.override_checkbox = QCheckBox("이 창에서 별도 설정", self)
        self.override_checkbox.setObjectName("hotkeyOverrideCheckBox")
        option_row.addWidget(self.override_checkbox)
        self.enabled_checkbox = QCheckBox("이 단축키 사용", self)
        self.enabled_checkbox.setObjectName("hotkeyEnabledCheckBox")
        option_row.addWidget(self.enabled_checkbox)
        option_row.addStretch(1)
        editor.addLayout(option_row)

        chord_row = QHBoxLayout()
        chord_row.addWidget(QLabel("단축키", self))
        self.chord_label = QLabel("—", self)
        self.chord_label.setObjectName("hotkeyChordLabel")
        chord_row.addWidget(self.chord_label)
        self.capture_button = QPushButton("새 단축키 입력", self)
        self.capture_button.setObjectName("captureHotkeyButton")
        chord_row.addWidget(self.capture_button)
        chord_row.addStretch(1)
        editor.addLayout(chord_row)
        root.addLayout(editor)

        self.status_label = QLabel("단축키 설정을 불러오세요.", self)
        self.status_label.setObjectName("hotkeySettingsStatusLabel")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.save_button = QPushButton("현재 범위 저장", self)
        self.save_button.setObjectName("saveHotkeysButton")
        self.save_button.setDefault(True)
        footer.addWidget(self.save_button)
        self.close_button = QPushButton("닫기", self)
        self.close_button.setObjectName("closeHotkeysButton")
        footer.addWidget(self.close_button)
        root.addLayout(footer)

        self.binding_table.currentCellChanged.connect(self._selection_changed)
        self.scope_combo.currentIndexChanged.connect(self._scope_changed)
        self.direct_region_combo.currentIndexChanged.connect(
            self._direct_region_choice_changed
        )
        self.add_direct_button.clicked.connect(self._add_direct_region_binding)
        self.remove_direct_button.clicked.connect(self._remove_direct_region_binding)
        self.override_checkbox.toggled.connect(self._override_toggled)
        self.enabled_checkbox.toggled.connect(self._enabled_toggled)
        self.capture_button.clicked.connect(self._toggle_capture)
        self.save_button.clicked.connect(self._request_save)
        self.close_button.clicked.connect(self.reject)
        self._update_editor()

    @property
    def profile(self) -> GameProfile | None:
        return self._profile

    @property
    def selected_scope_id(self) -> str | None:
        if self.scope_combo.currentData() == _PROFILE_SCOPE:
            return None if self._profile is None else self._profile.id
        return None

    def load_configuration(
        self,
        configuration: HotkeyConfiguration,
        active_profile: GameProfile | None = None,
    ) -> None:
        if not isinstance(configuration, HotkeyConfiguration):
            raise TypeError("configuration must be HotkeyConfiguration.")
        if active_profile is not None and not isinstance(active_profile, GameProfile):
            raise TypeError("active_profile must be GameProfile or None.")
        expected_profile_id = None if active_profile is None else active_profile.id
        validate_hotkey_scope(None, configuration.global_bindings)
        validate_hotkey_scope(expected_profile_id, configuration.profile_bindings)
        resolve_effective_hotkeys(configuration.global_bindings)
        resolve_effective_hotkeys(
            configuration.global_bindings,
            active_profile,
            configuration.profile_bindings,
        )

        self._configuration = configuration
        self._profile = active_profile
        self._global_bindings = list(configuration.global_bindings)
        self._profile_bindings = list(configuration.profile_bindings)
        self._cancel_capture()
        self._syncing = True
        try:
            while self.scope_combo.count() > 1:
                self.scope_combo.removeItem(1)
            if active_profile is not None:
                self.scope_combo.addItem("현재 창 Profile", _PROFILE_SCOPE)
            self.scope_combo.setCurrentIndex(0)
        finally:
            self._syncing = False
        self._refresh_region_choices()
        self._refresh_table()
        self.status_label.setText("저장 전에 실제 사용 단축키의 중복을 확인합니다.")
        self._show_validation_state()

    def build_save_request(self) -> HotkeySettingsSaveRequest:
        if self._configuration is None:
            raise ValueError("저장할 단축키 설정이 없습니다.")
        global_bindings = self._ordered_bindings(self._global_bindings, None)
        profile_id = None if self._profile is None else self._profile.id
        profile_bindings = self._ordered_bindings(
            self._profile_bindings,
            profile_id,
        )
        validate_hotkey_scope(None, global_bindings)
        validate_hotkey_scope(profile_id, profile_bindings)
        resolve_effective_hotkeys(global_bindings)
        resolve_effective_hotkeys(global_bindings, self._profile, profile_bindings)
        if self.scope_combo.currentData() == _PROFILE_SCOPE:
            if self._profile is None:
                raise ValueError("현재 창 Profile이 없습니다.")
            return HotkeySettingsSaveRequest(self._profile.id, profile_bindings)
        return HotkeySettingsSaveRequest(None, global_bindings)

    def show_saved(self, configuration: HotkeyConfiguration) -> None:
        scope = self.scope_combo.currentData()
        self.load_configuration(configuration, self._profile)
        index = self.scope_combo.findData(scope)
        if index >= 0:
            self.scope_combo.setCurrentIndex(index)
        self.status_label.setText("단축키 설정을 저장하고 즉시 적용했습니다.")

    def show_save_error(self, message: str) -> None:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be non-empty text.")
        self.status_label.setText(message)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._capturing:
            super().keyPressEvent(event)
            return
        try:
            key = Qt.Key(event.key())
        except ValueError:
            key = None
        key_name = None if key is None else _KEY_NAMES.get(key)
        if key_name is None:
            self.status_label.setText(
                "지원되는 문자, 숫자, F키 또는 탐색 키를 눌러 주세요. F12는 사용할 수 없습니다."
            )
            event.accept()
            return
        modifiers = event.modifiers()
        chord = HotkeyChord(
            key_name,
            ctrl=bool(modifiers & Qt.KeyboardModifier.ControlModifier),
            alt=bool(modifiers & Qt.KeyboardModifier.AltModifier),
            shift=bool(modifiers & Qt.KeyboardModifier.ShiftModifier),
            win=bool(modifiers & Qt.KeyboardModifier.MetaModifier),
        )
        self._capturing = False
        self.capture_button.setText("새 단축키 입력")
        self._set_selected_chord(chord)
        event.accept()

    def _request_save(self) -> None:
        try:
            request = self.build_save_request()
        except (HotkeyRegistryError, TypeError, ValueError) as error:
            self.status_label.setText(self._friendly_error(error))
            return
        self.save_requested.emit(request)

    def _refresh_table(self) -> None:
        selected = self._selected_identity()
        self._syncing = True
        try:
            self.binding_table.setRowCount(0)
            for action in _REGULAR_ACTIONS:
                self._append_row(action, None)
            for binding in self._profile_bindings:
                if binding.action is HotkeyAction.TRANSLATE_REGION:
                    self._append_row(binding.action, binding.region_id)
            if selected is not None:
                self._select_identity(*selected)
            if self.binding_table.currentRow() < 0 and self.binding_table.rowCount():
                self.binding_table.setCurrentCell(0, 0)
                self.binding_table.selectRow(0)
        finally:
            self._syncing = False
        self._update_editor()

    def _append_row(self, action: HotkeyAction, region_id: str | None) -> None:
        row = self.binding_table.rowCount()
        self.binding_table.insertRow(row)
        action_item = QTableWidgetItem(self._action_text(action, region_id))
        action_item.setData(Qt.ItemDataRole.UserRole, action.value)
        action_item.setData(Qt.ItemDataRole.UserRole + 1, region_id)
        self.binding_table.setItem(row, 0, action_item)
        global_binding = self._find_binding(
            self._global_bindings,
            action,
            region_id,
        )
        profile_binding = self._find_binding(
            self._profile_bindings,
            action,
            region_id,
        )
        self.binding_table.setItem(row, 1, QTableWidgetItem(self._binding_text(global_binding)))
        profile_text = (
            "창 설정 없음"
            if self._profile is None
            else (
                self._binding_text(profile_binding)
                if profile_binding is not None
                else "전체 설정 사용"
            )
        )
        self.binding_table.setItem(row, 2, QTableWidgetItem(profile_text))
        effective = profile_binding if profile_binding is not None else global_binding
        effective_text = self._binding_text(effective)
        if effective is not None:
            scope = "현재 창" if effective.game_profile_id is not None else "전체 창"
            effective_text = f"{effective_text} · {scope}"
        self.binding_table.setItem(row, 3, QTableWidgetItem(effective_text))

    def _update_editor(self) -> None:
        identity = self._selected_identity()
        has_configuration = self._configuration is not None
        self.scope_combo.setEnabled(has_configuration)
        self.save_button.setEnabled(has_configuration)
        if identity is None:
            self.selected_action_label.setText("동작을 선택하세요.")
            self.override_checkbox.setEnabled(False)
            self.enabled_checkbox.setEnabled(False)
            self.capture_button.setEnabled(False)
            self.chord_label.setText("—")
            self._update_direct_action_states()
            return
        action, region_id = identity
        self.selected_action_label.setText(self._action_text(action, region_id))
        direct_region = action is HotkeyAction.TRANSLATE_REGION
        profile_scope = self.scope_combo.currentData() == _PROFILE_SCOPE
        bindings = self._profile_bindings if profile_scope else self._global_bindings
        binding = self._find_binding(bindings, action, region_id)

        self._syncing = True
        try:
            self.override_checkbox.setVisible(self._profile is not None)
            self.override_checkbox.setChecked(profile_scope and binding is not None)
            self.enabled_checkbox.setChecked(
                False if binding is None else binding.enabled
            )
        finally:
            self._syncing = False
        editable = has_configuration and (not direct_region or profile_scope)
        self.override_checkbox.setEnabled(
            editable and profile_scope and not direct_region
        )
        binding_editable = editable and (not profile_scope or binding is not None)
        self.enabled_checkbox.setEnabled(binding_editable and binding is not None)
        self.capture_button.setEnabled(editable and (not profile_scope or binding is not None))
        self.chord_label.setText("—" if binding is None else binding.chord.display_text)
        if direct_region:
            self.status_label.setText(
                "현재 창 범위에서 이 영역 단축키를 수정하거나 삭제할 수 있습니다."
            )
        self._update_direct_action_states()

    def _scope_changed(self, _index: int) -> None:
        if self._syncing:
            return
        self._cancel_capture()
        self._update_editor()

    def _direct_region_choice_changed(self, _index: int) -> None:
        if self._syncing:
            return
        self._cancel_capture()
        self._update_direct_action_states()

    def _selection_changed(
        self,
        _current_row: int,
        _current_column: int,
        _previous_row: int,
        _previous_column: int,
    ) -> None:
        if self._syncing:
            return
        self._cancel_capture()
        self._update_editor()

    def _override_toggled(self, checked: bool) -> None:
        if self._syncing or self.scope_combo.currentData() != _PROFILE_SCOPE:
            return
        identity = self._selected_identity()
        if identity is None or identity[0] is HotkeyAction.TRANSLATE_REGION:
            return
        action, region_id = identity
        existing = self._find_binding(self._profile_bindings, action, region_id)
        if not checked:
            if existing is not None:
                self._profile_bindings.remove(existing)
            self._refresh_table()
            self._show_validation_state()
            return
        if existing is None:
            inherited = self._find_binding(self._global_bindings, action, None)
            if inherited is None:
                self._syncing = True
                try:
                    self.override_checkbox.setChecked(False)
                finally:
                    self._syncing = False
                self.status_label.setText(
                    "먼저 전체 창 범위에서 이 동작의 단축키를 설정해 주세요."
                )
                return
            self._profile_bindings.append(
                HotkeyBinding(
                    id=self._new_id(),
                    game_profile_id=self._profile.id if self._profile else None,
                    region_id=None,
                    action=action,
                    chord=inherited.chord,
                    enabled=inherited.enabled,
                )
            )
        self._refresh_table()
        self._select_identity(action, region_id)
        self._show_validation_state()

    def _enabled_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        identity = self._selected_identity()
        if identity is None:
            return
        action, region_id = identity
        bindings = (
            self._profile_bindings
            if self.scope_combo.currentData() == _PROFILE_SCOPE
            else self._global_bindings
        )
        existing = self._find_binding(bindings, action, region_id)
        if existing is None:
            return
        self._replace_binding(bindings, replace(existing, enabled=checked))
        self._refresh_table()
        self._select_identity(action, region_id)
        self._show_validation_state()

    def _toggle_capture(self) -> None:
        if self._capturing:
            self._cancel_capture()
            return
        self._start_capture()

    def _start_capture(self, direct_region_id: str | None = None) -> None:
        self._pending_direct_region_id = direct_region_id
        self._capturing = True
        self.capture_button.setEnabled(True)
        self.capture_button.setText("입력 취소")
        self.status_label.setText("사용할 키 조합을 지금 눌러 주세요.")
        self._update_direct_action_states()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _cancel_capture(self) -> None:
        self._capturing = False
        self._pending_direct_region_id = None
        self.capture_button.setText("새 단축키 입력")
        self._update_direct_action_states()

    def _set_selected_chord(self, chord: HotkeyChord) -> None:
        pending_region_id = self._pending_direct_region_id
        self._pending_direct_region_id = None
        if pending_region_id is not None:
            self._create_direct_region_binding(pending_region_id, chord)
            return
        identity = self._selected_identity()
        if identity is None:
            return
        action, region_id = identity
        profile_scope = self.scope_combo.currentData() == _PROFILE_SCOPE
        bindings = self._profile_bindings if profile_scope else self._global_bindings
        existing = self._find_binding(bindings, action, region_id)
        if existing is None:
            if profile_scope:
                return
            existing = HotkeyBinding(
                id=self._new_id(),
                game_profile_id=None,
                region_id=None,
                action=action,
                chord=chord,
                enabled=True,
            )
            bindings.append(existing)
        else:
            self._replace_binding(bindings, replace(existing, chord=chord))
        self._refresh_table()
        self._select_identity(action, region_id)
        self._show_validation_state()

    def _refresh_region_choices(self) -> None:
        selected_region_id = self.direct_region_combo.currentData()
        self._syncing = True
        try:
            self.direct_region_combo.clear()
            if self._profile is not None:
                for region in self._profile.regions:
                    if region.enabled:
                        self.direct_region_combo.addItem(region.name, region.id)
            selected_index = self.direct_region_combo.findData(selected_region_id)
            if selected_index >= 0:
                self.direct_region_combo.setCurrentIndex(selected_index)
        finally:
            self._syncing = False
        self._update_direct_action_states()

    def _add_direct_region_binding(self) -> None:
        if self.scope_combo.currentData() != _PROFILE_SCOPE or self._profile is None:
            self.status_label.setText("현재 창 Profile 범위에서만 추가할 수 있습니다.")
            return
        region_id = self.direct_region_combo.currentData()
        if not isinstance(region_id, str):
            self.status_label.setText("사용할 수 있는 창 영역을 선택해 주세요.")
            return
        region = self._profile.region(region_id)
        if region is None or not region.enabled:
            self.status_label.setText(
                "현재 창 Profile의 활성화된 영역만 선택할 수 있습니다."
            )
            return
        existing = self._find_binding(
            self._profile_bindings,
            HotkeyAction.TRANSLATE_REGION,
            region_id,
        )
        if existing is not None:
            self.status_label.setText("이 영역의 직접 단축키가 이미 있습니다.")
            return
        self._start_capture(region_id)

    def _create_direct_region_binding(
        self,
        region_id: str,
        chord: HotkeyChord,
    ) -> None:
        if self.scope_combo.currentData() != _PROFILE_SCOPE or self._profile is None:
            self.status_label.setText("현재 창 Profile 범위가 더 이상 활성 상태가 아닙니다.")
            return
        region = self._profile.region(region_id)
        if region is None or not region.enabled:
            self.status_label.setText(
                "현재 창 Profile의 활성화된 영역만 선택할 수 있습니다."
            )
            return
        if self._find_binding(
            self._profile_bindings,
            HotkeyAction.TRANSLATE_REGION,
            region_id,
        ) is not None:
            self.status_label.setText("이 영역의 직접 단축키가 이미 있습니다.")
            return
        self._profile_bindings.append(
            HotkeyBinding(
                id=self._new_id(),
                game_profile_id=self._profile.id,
                region_id=region_id,
                action=HotkeyAction.TRANSLATE_REGION,
                chord=chord,
                enabled=True,
            )
        )
        self._refresh_table()
        self._select_identity(HotkeyAction.TRANSLATE_REGION, region_id)
        self._show_validation_state()

    def _remove_direct_region_binding(self) -> None:
        if self.scope_combo.currentData() != _PROFILE_SCOPE:
            return
        identity = self._selected_identity()
        if identity is None or identity[0] is not HotkeyAction.TRANSLATE_REGION:
            return
        binding = self._find_binding(
            self._profile_bindings,
            HotkeyAction.TRANSLATE_REGION,
            identity[1],
        )
        if binding is None:
            return
        self._cancel_capture()
        self._profile_bindings.remove(binding)
        self._refresh_table()
        self._show_validation_state()

    def _update_direct_action_states(self) -> None:
        profile_scope = (
            self._configuration is not None
            and self._profile is not None
            and self.scope_combo.currentData() == _PROFILE_SCOPE
        )
        region_id = self.direct_region_combo.currentData()
        selectable_region = None
        if profile_scope and isinstance(region_id, str) and self._profile is not None:
            selectable_region = self._profile.region(region_id)
        existing = None
        if selectable_region is not None and selectable_region.enabled:
            existing = self._find_binding(
                self._profile_bindings,
                HotkeyAction.TRANSLATE_REGION,
                selectable_region.id,
            )
        selected = self._selected_identity()
        selected_direct = (
            selected is not None
            and selected[0] is HotkeyAction.TRANSLATE_REGION
            and self._find_binding(
                self._profile_bindings,
                HotkeyAction.TRANSLATE_REGION,
                selected[1],
            )
            is not None
        )
        self.direct_region_combo.setEnabled(profile_scope and not self._capturing)
        self.add_direct_button.setEnabled(
            profile_scope
            and selectable_region is not None
            and selectable_region.enabled
            and existing is None
            and not self._capturing
        )
        self.remove_direct_button.setEnabled(
            profile_scope and selected_direct and not self._capturing
        )

    def _show_validation_state(self) -> None:
        if self._configuration is None:
            return
        try:
            global_bindings = self._ordered_bindings(self._global_bindings, None)
            profile_id = None if self._profile is None else self._profile.id
            profile_bindings = self._ordered_bindings(
                self._profile_bindings,
                profile_id,
            )
            resolve_effective_hotkeys(global_bindings)
            resolve_effective_hotkeys(
                global_bindings,
                self._profile,
                profile_bindings,
            )
        except (HotkeyRegistryError, TypeError, ValueError) as error:
            self.status_label.setText(self._friendly_error(error))
        else:
            self.status_label.setText("중복 없이 사용할 수 있는 단축키 설정입니다.")

    def _selected_identity(self) -> tuple[HotkeyAction, str | None] | None:
        row = self.binding_table.currentRow()
        if row < 0:
            return None
        item = self.binding_table.item(row, 0)
        if item is None:
            return None
        action_value = item.data(Qt.ItemDataRole.UserRole)
        region_id = item.data(Qt.ItemDataRole.UserRole + 1)
        if not isinstance(action_value, str):
            return None
        return HotkeyAction(action_value), region_id if isinstance(region_id, str) else None

    def _select_identity(self, action: HotkeyAction, region_id: str | None) -> None:
        for row in range(self.binding_table.rowCount()):
            item = self.binding_table.item(row, 0)
            if (
                item is not None
                and item.data(Qt.ItemDataRole.UserRole) == action.value
                and item.data(Qt.ItemDataRole.UserRole + 1) == region_id
            ):
                self.binding_table.setCurrentCell(row, 0)
                self.binding_table.selectRow(row)
                return

    def _action_text(self, action: HotkeyAction, region_id: str | None) -> str:
        if action is HotkeyAction.TRANSLATE_REGION and self._profile is not None:
            region = self._profile.region(region_id or "")
            if region is not None:
                return f"{region.name} 영역 번역"
        return HOTKEY_ACTION_LABELS[action]

    @staticmethod
    def _binding_text(binding: HotkeyBinding | None) -> str:
        if binding is None:
            return "설정 안 됨"
        suffix = "" if binding.enabled else " · 꺼짐"
        return f"{binding.chord.display_text}{suffix}"

    @staticmethod
    def _find_binding(
        bindings: list[HotkeyBinding],
        action: HotkeyAction,
        region_id: str | None,
    ) -> HotkeyBinding | None:
        return next(
            (
                binding
                for binding in bindings
                if binding.action is action and binding.region_id == region_id
            ),
            None,
        )

    @staticmethod
    def _replace_binding(
        bindings: list[HotkeyBinding],
        updated: HotkeyBinding,
    ) -> None:
        bindings[:] = [
            updated if binding.id == updated.id else binding for binding in bindings
        ]

    @staticmethod
    def _ordered_bindings(
        bindings: list[HotkeyBinding],
        profile_id: str | None,
    ) -> tuple[HotkeyBinding, ...]:
        regular = {
            binding.action: binding
            for binding in bindings
            if binding.action is not HotkeyAction.TRANSLATE_REGION
        }
        direct = [
            binding
            for binding in bindings
            if binding.action is HotkeyAction.TRANSLATE_REGION
        ]
        ordered = [action for action in _REGULAR_ACTIONS if action in regular]
        result = tuple(regular[action] for action in ordered) + tuple(direct)
        validate_hotkey_scope(profile_id, result)
        return result

    def _new_id(self) -> str:
        value = str(self._id_factory())
        if not value:
            raise ValueError("id_factory must produce a non-empty value.")
        return value

    @staticmethod
    def _friendly_error(error: Exception) -> str:
        if isinstance(error, HotkeyChordConflictError):
            return f"{error.chord.display_text} 단축키가 두 동작에 중복되어 있습니다."
        if isinstance(error, HotkeyRegistryError):
            return "단축키 범위 또는 연결된 창 영역을 다시 확인해 주세요."
        return str(error)


__all__ = ["HotkeySettingsDialog", "HotkeySettingsSaveRequest"]
