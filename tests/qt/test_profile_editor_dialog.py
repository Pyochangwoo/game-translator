from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from game_translator.domain.models import CapturedFrame, NormalizedRect, RegionType
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.presentation.qt.profile_editor_dialog import (
    ProfileEditorDialog,
    ProfileRegionTestRequest,
    ProfileScreenRegionEditRequest,
)


def _frame() -> CapturedFrame:
    return CapturedFrame(
        width=320,
        height=180,
        stride=1280,
        data=b"\x20\x40\x80\xff" * (320 * 180),
        capture_ms=2.0,
    )


def _profile() -> GameProfile:
    dialogue_id = str(uuid4())
    choice_id = str(uuid4())
    regions = (
        OcrRegion(
            id=dialogue_id,
            name="Dialogue",
            region_type=RegionType.DIALOGUE,
            rect=NormalizedRect(x=0.1, y=0.65, width=0.8, height=0.2),
            enabled=True,
            is_additional_target=False,
            ocr_options=OcrRecognitionOptions(
                model=OcrModelVariant.SMALL,
                confidence_threshold=0.55,
                preprocess=OcrPreprocessOptions(
                    scale=2.0,
                    grayscale=True,
                    contrast=1.2,
                    threshold=None,
                    sharpen=0.5,
                ),
            ),
            context_enabled=True,
        ),
        OcrRegion(
            id=choice_id,
            name="Choices",
            region_type=RegionType.CHOICE,
            rect=NormalizedRect(x=0.15, y=0.2, width=0.7, height=0.3),
            enabled=True,
            is_additional_target=True,
            ocr_options=OcrRecognitionOptions(
                model=OcrModelVariant.TINY,
                confidence_threshold=0.4,
                preprocess=OcrPreprocessOptions(
                    scale=1.5,
                    grayscale=False,
                    contrast=1.0,
                    threshold=128,
                    sharpen=0.0,
                ),
            ),
            context_enabled=False,
            overlay_anchor="BELOW",
        ),
    )
    now = datetime(2026, 8, 22, 6, 0, tzinfo=UTC)
    return GameProfile(
        id=str(uuid4()),
        game_id=str(uuid4()),
        game_name="Pokémon Insurgence",
        name="기본 설정",
        matcher=WindowMatcher(
            process_name="Game.exe",
            window_class="RGSS Player",
            title_pattern=r"\APokémon Insurgence\Z",
        ),
        default_region_id=dialogue_id,
        regions=regions,
        created_at=now,
        updated_at=now,
    )


def test_dialog_round_trips_snapshot_and_protects_one_default_region(qtbot) -> None:
    profile = _profile()
    dialog = ProfileEditorDialog()
    qtbot.addWidget(dialog)
    dialog.load_profile(profile, _frame(), persisted=False)
    dialog.show()

    assert dialog.windowTitle() == "창별 번역 영역 설정"
    assert dialog.auto_translation_checkbox.text().startswith("이 창의 새 대사")
    assert dialog.screen_region_button.text() == "실제 번역 대상 창 위에서 영역 지정"
    assert dialog.build_profile_snapshot() == profile
    assert dialog.region_list.count() == 2
    assert dialog.default_checkbox.isChecked()
    assert not dialog.default_checkbox.isEnabled()
    assert not dialog.enabled_checkbox.isEnabled()
    assert not dialog.additional_checkbox.isEnabled()
    assert not dialog.remove_region_button.isEnabled()
    assert not dialog.delete_profile_button.isEnabled()
    assert not dialog.auto_translation_checkbox.isChecked()
    dialog.auto_translation_checkbox.click()

    dialog.region_list.setCurrentRow(1)
    assert dialog.additional_checkbox.isChecked()
    assert dialog.default_checkbox.isEnabled()
    qtbot.mouseClick(dialog.default_checkbox, Qt.MouseButton.LeftButton)

    snapshot = dialog.build_profile_snapshot()
    assert snapshot.auto_translation.enabled
    assert snapshot.default_region_id == profile.regions[1].id
    assert snapshot.default_region.enabled
    assert not snapshot.default_region.is_additional_target
    assert dialog.default_checkbox.isChecked()
    assert not dialog.default_checkbox.isEnabled()
    assert not dialog.remove_region_button.isEnabled()

    qtbot.mouseClick(dialog.add_region_button, Qt.MouseButton.LeftButton)
    assert dialog.region_list.count() == 3
    assert dialog.selected_region is not None
    assert dialog.selected_region.ocr_options.confidence_threshold == 0.5
    assert dialog.remove_region_button.isEnabled()
    qtbot.mouseClick(dialog.remove_region_button, Qt.MouseButton.LeftButton)
    assert dialog.region_list.count() == 2


def test_dialog_requests_live_screen_edit_and_applies_confirmed_rect(qtbot) -> None:
    profile = _profile()
    dialog = ProfileEditorDialog()
    qtbot.addWidget(dialog)
    dialog.load_profile(profile, _frame())
    dialog.show()

    with qtbot.waitSignal(dialog.screen_region_requested) as signal:
        qtbot.mouseClick(dialog.screen_region_button, Qt.MouseButton.LeftButton)
    request = signal.args[0]
    assert isinstance(request, ProfileScreenRegionEditRequest)
    assert request.profile_id == profile.id
    assert request.profile_updated_at == profile.updated_at
    assert request.region_id == profile.default_region_id

    updated_rect = NormalizedRect(0.05, 0.5, 0.9, 0.3)
    dialog.apply_screen_region_rect(request.region_id, updated_rect)
    assert dialog.build_profile_snapshot().default_region.rect == updated_rect


def test_dialog_emits_valid_snapshots_refresh_and_plain_ocr_requests(qtbot) -> None:
    profile = _profile()
    dialog = ProfileEditorDialog()
    qtbot.addWidget(dialog)
    dialog.load_profile(profile, _frame())
    dialog.show()

    dialog.region_list.setCurrentRow(1)
    dialog.region_name_edit.setText("Battle choices")
    dialog.region_name_edit.editingFinished.emit()

    with qtbot.waitSignal(dialog.ocr_test_requested) as ocr_signal:
        qtbot.mouseClick(dialog.ocr_test_button, Qt.MouseButton.LeftButton)
    requested = ocr_signal.args[0]
    assert isinstance(requested, ProfileRegionTestRequest)
    assert requested.region.name == "Battle choices"
    assert requested.profile.region(requested.region.id) == requested.region

    with qtbot.waitSignal(dialog.refresh_capture_requested):
        qtbot.mouseClick(dialog.refresh_capture_button, Qt.MouseButton.LeftButton)

    dialog.profile_name_edit.setText("수정한 설정")
    with qtbot.waitSignal(dialog.save_requested) as save_signal:
        qtbot.mouseClick(dialog.save_button, Qt.MouseButton.LeftButton)
    snapshot = save_signal.args[0]
    assert isinstance(snapshot, GameProfile)
    assert snapshot.name == "수정한 설정"
    assert snapshot.regions[1].name == "Battle choices"

    dialog.show_ocr_busy()
    assert not dialog.save_button.isEnabled()
    dialog.show_ocr_result(
        text="<b>Never trust rich text</b>",
        mean_confidence=0.91,
        timing_text="OCR 120ms",
    )
    assert dialog.ocr_result_label.textFormat() is Qt.TextFormat.PlainText
    assert dialog.ocr_result_label.text() == "<b>Never trust rich text</b>"
    assert "91%" in dialog.status_label.text()
    assert dialog.save_button.isEnabled()


def test_persisted_profile_delete_requires_explicit_confirmation(
    qtbot,
    monkeypatch,
) -> None:
    profile = _profile()
    dialog = ProfileEditorDialog()
    qtbot.addWidget(dialog)
    dialog.load_profile(profile, persisted=True)
    dialog.show()
    assert dialog.delete_profile_button.isEnabled()

    answers = iter(
        (
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: next(answers),
    )
    emitted: list[str] = []
    dialog.delete_requested.connect(emitted.append)

    qtbot.mouseClick(dialog.delete_profile_button, Qt.MouseButton.LeftButton)
    assert emitted == []
    qtbot.mouseClick(dialog.delete_profile_button, Qt.MouseButton.LeftButton)
    assert emitted == [profile.id]


def test_dialog_round_trips_melonds_read_only_source_and_can_return_to_ocr(
    qtbot,
) -> None:
    base = _profile()
    direct_source = RegionTextSource(
        kind=TextSourceKind.MELONDS_GDB,
        melon_ds=MelonDsMemoryBinding(
            cpu=MelonDsCpu.ARM9,
            address=0x02012340,
            pointer_offsets=(0x10, -4),
            max_bytes=192,
            decoder_id="utf16le-nul",
            terminator=b"\x00\x00",
        ),
        fallback_to_ocr=True,
    )
    profile = replace(
        base,
        regions=(base.regions[0], replace(base.regions[1], text_source=direct_source)),
        melon_ds_endpoint=MelonDsEndpoint(
            arm9_port=3333,
            arm7_port=3334,
            timeout_ms=175,
            expected_game_identity="ADAE",
        ),
    )
    dialog = ProfileEditorDialog()
    qtbot.addWidget(dialog)
    dialog.load_profile(profile, _frame())
    dialog.show()
    dialog.region_list.setCurrentRow(1)

    assert (
        TextSourceKind(dialog.text_source_combo.currentData())
        is TextSourceKind.MELONDS_GDB
    )
    assert dialog.melon_ds_warning_label.isVisible()
    assert dialog.melon_ds_game_code_edit.text() == "ADAE"
    assert dialog.melon_ds_address_edit.text() == "0x02012340"
    assert dialog.build_profile_snapshot() == profile

    dialog.text_source_combo.setCurrentIndex(
        dialog.text_source_combo.findData(TextSourceKind.SCREEN_OCR)
    )
    snapshot = dialog.build_profile_snapshot()
    assert snapshot.regions[1].text_source == RegionTextSource()
    assert snapshot.melon_ds_endpoint is None
    assert not dialog.melon_ds_warning_label.isVisible()


def test_dialog_requires_rom_game_code_for_melonds_source(qtbot) -> None:
    dialog = ProfileEditorDialog()
    qtbot.addWidget(dialog)
    dialog.load_profile(_profile(), _frame())
    dialog.text_source_combo.setCurrentIndex(
        dialog.text_source_combo.findData(TextSourceKind.MELONDS_GDB)
    )
    dialog.melon_ds_game_code_edit.clear()

    try:
        dialog.build_profile_snapshot()
    except ValueError as error:
        assert "Game Code" in str(error)
    else:
        raise AssertionError("melonDS source must require a ROM Game Code")
