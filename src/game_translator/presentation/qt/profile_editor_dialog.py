from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import (
    CapturedFrame,
    NormalizedRect,
    RegionType,
)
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
from game_translator.presentation.qt.region_canvas import RegionCanvas

_REGION_TYPE_LABELS = {
    RegionType.DIALOGUE: "대화",
    RegionType.CHOICE: "선택지",
    RegionType.BATTLE: "전투",
    RegionType.DESCRIPTION: "설명",
    RegionType.MENU: "메뉴",
    RegionType.CUSTOM: "직접 지정",
}

_OCR_MODEL_LABELS = {
    OcrModelVariant.TINY: "속도 우선",
    OcrModelVariant.SMALL: "정확도 우선",
}

_OVERLAY_ANCHORS = (
    ("자동 배치", "AUTO"),
    ("영역 위", "ABOVE"),
    ("영역 아래", "BELOW"),
    ("영역 왼쪽", "LEFT"),
    ("영역 오른쪽", "RIGHT"),
)

_TEXT_SOURCE_LABELS = (
    ("화면 글자 인식 (OCR)", TextSourceKind.SCREEN_OCR),
    ("melonDS 대사 직접 읽기 (실험)", TextSourceKind.MELONDS_GDB),
)

_MELONDS_CPU_LABELS = (
    ("ARM9 (일반적인 선택)", MelonDsCpu.ARM9),
    ("ARM7", MelonDsCpu.ARM7),
)

_MELONDS_DECODER_LABELS = (
    ("영문 ASCII", "ascii-nul"),
    ("UTF-8", "utf8-nul"),
    ("UTF-16 LE", "utf16le-nul"),
)


def _parse_integer(text: str, field_name: str) -> int:
    value = text.strip()
    if not value:
        raise ValueError(f"{field_name}을(를) 입력해 주세요.")
    try:
        return int(value, 0)
    except ValueError:
        raise ValueError(
            f"{field_name}은(는) 10진수 또는 0x로 시작하는 16진수여야 합니다."
        ) from None


def _parse_pointer_offsets(text: str) -> tuple[int, ...]:
    value = text.strip()
    if not value:
        return ()
    parts = tuple(part.strip() for part in value.split(","))
    if any(not part for part in parts):
        raise ValueError("포인터 이동값은 쉼표로 구분해 입력해 주세요.")
    return tuple(_parse_integer(part, "포인터 이동값") for part in parts)


def _parse_hex_bytes(text: str) -> bytes:
    value = text.strip().replace(" ", "")
    if value.lower().startswith("0x"):
        value = value[2:]
    if not value or len(value) % 2:
        raise ValueError("문장 끝 표시는 짝수 자리의 16진수여야 합니다.")
    try:
        return bytes.fromhex(value)
    except ValueError:
        raise ValueError("문장 끝 표시는 00 또는 0000 같은 16진수여야 합니다.") from None


@dataclass(frozen=True, slots=True)
class ProfileRegionTestRequest:
    profile: GameProfile
    region: OcrRegion

    def __post_init__(self) -> None:
        if not isinstance(self.profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        if not isinstance(self.region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if self.profile.region(self.region.id) != self.region:
            raise ValueError("region must belong to the Profile snapshot.")


@dataclass(frozen=True, slots=True)
class ProfileScreenRegionEditRequest:
    profile_id: str
    profile_updated_at: datetime
    region_id: str
    rect: NormalizedRect

    def __post_init__(self) -> None:
        if not isinstance(self.profile_id, str) or not self.profile_id:
            raise ValueError("profile_id must be non-empty.")
        if not isinstance(self.profile_updated_at, datetime):
            raise TypeError("profile_updated_at must be a datetime.")
        if not isinstance(self.region_id, str) or not self.region_id:
            raise ValueError("region_id must be non-empty.")
        if not isinstance(self.rect, NormalizedRect):
            raise TypeError("rect must be NormalizedRect.")


class ProfileEditorDialog(QDialog):
    """Non-technical editor for one game profile and its OCR regions."""

    save_requested = Signal(object)
    delete_requested = Signal(str)
    ocr_test_requested = Signal(object)
    refresh_capture_requested = Signal()
    screen_region_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("profileEditorDialog")
        self.setWindowTitle("창별 번역 영역 설정")
        self.resize(1180, 760)
        self.setMinimumSize(900, 620)

        self._profile: GameProfile | None = None
        self._regions: list[OcrRegion] = []
        self._default_region_id: str | None = None
        self._persisted = False
        self._syncing = False
        self._busy = False

        root_layout = QVBoxLayout(self)
        title = QLabel("번역 대상 화면에서 번역할 곳 정하기", self)
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        root_layout.addWidget(title)

        description = QLabel(
            "번역 대상 화면 위의 색상 상자 안쪽을 드래그하면 이동합니다. 선택한 상자의 "
            "흰색 손잡이 8개 또는 테두리를 드래그하면 크기를 바꿀 수 있습니다. "
            "기본 영역은 항상 하나 유지됩니다. 저장한 추가 영역도 번역 범위에 따라 함께 읽습니다.",
            self,
        )
        description.setWordWrap(True)
        root_layout.addWidget(description)

        profile_row = QHBoxLayout()
        profile_row.addWidget(QLabel("설정 이름", self))
        self.profile_name_edit = QLineEdit(self)
        self.profile_name_edit.setObjectName("profileNameEdit")
        self.profile_name_edit.setMaxLength(200)
        self.profile_name_edit.setPlaceholderText("예: Pokémon Insurgence 기본 설정")
        profile_row.addWidget(self.profile_name_edit, 1)
        self.game_name_label = QLabel("연결된 번역 대상 창 없음", self)
        self.game_name_label.setObjectName("profileGameName")
        self.game_name_label.setTextFormat(Qt.TextFormat.PlainText)
        profile_row.addWidget(self.game_name_label)
        root_layout.addLayout(profile_row)

        self.auto_translation_checkbox = QCheckBox(
            "이 창의 새 대사가 완성되면 자동으로 번역",
            self,
        )
        self.auto_translation_checkbox.setObjectName("autoTranslationCheck")
        self.auto_translation_checkbox.setToolTip(
            "저장된 기본 영역만 감시하며, 같은 대사는 한 번만 번역합니다."
        )
        root_layout.addWidget(self.auto_translation_checkbox)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        splitter.setObjectName("profileEditorSplitter")
        self.canvas = RegionCanvas(splitter)
        splitter.addWidget(self.canvas)

        inspector_scroll = QScrollArea(splitter)
        inspector_scroll.setWidgetResizable(True)
        inspector_scroll.setMinimumWidth(360)
        self.inspector = QWidget(inspector_scroll)
        inspector_layout = QVBoxLayout(self.inspector)

        melon_ds_title = QLabel("melonDS 직접 대사 읽기 (실험)", self.inspector)
        melon_ds_title.setStyleSheet("font-weight: 700;")
        inspector_layout.addWidget(melon_ds_title)
        self.melon_ds_warning_label = QLabel(
            "지원 ROM의 대사 메모리 주소를 알고 있을 때만 사용하세요. melonDS에서 JIT를 끄고 "
            "GDB를 켜야 합니다. GDB 서버에는 인증이 없으므로 Windows 방화벽에서 외부 접속을 "
            "차단하고, 다른 디버거와 동시에 연결하지 마세요.",
            self.inspector,
        )
        self.melon_ds_warning_label.setObjectName("melonDsSecurityWarning")
        self.melon_ds_warning_label.setTextFormat(Qt.TextFormat.PlainText)
        self.melon_ds_warning_label.setWordWrap(True)
        self.melon_ds_warning_label.setStyleSheet(
            "background: #fff7ed; color: #7c2d12; border: 1px solid #fdba74; "
            "padding: 7px;"
        )
        inspector_layout.addWidget(self.melon_ds_warning_label)

        self.melon_ds_endpoint_form = QWidget(self.inspector)
        endpoint_form = QFormLayout(self.melon_ds_endpoint_form)
        endpoint_form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.melon_ds_arm9_port_spin = QSpinBox(self.melon_ds_endpoint_form)
        self.melon_ds_arm9_port_spin.setObjectName("melonDsArm9Port")
        self.melon_ds_arm9_port_spin.setRange(1, 65_535)
        self.melon_ds_arm9_port_spin.setValue(3333)
        endpoint_form.addRow("ARM9 포트", self.melon_ds_arm9_port_spin)
        self.melon_ds_arm7_port_spin = QSpinBox(self.melon_ds_endpoint_form)
        self.melon_ds_arm7_port_spin.setObjectName("melonDsArm7Port")
        self.melon_ds_arm7_port_spin.setRange(1, 65_535)
        self.melon_ds_arm7_port_spin.setValue(3334)
        endpoint_form.addRow("ARM7 포트", self.melon_ds_arm7_port_spin)
        self.melon_ds_timeout_spin = QSpinBox(self.melon_ds_endpoint_form)
        self.melon_ds_timeout_spin.setObjectName("melonDsTimeout")
        self.melon_ds_timeout_spin.setRange(10, 5_000)
        self.melon_ds_timeout_spin.setValue(150)
        self.melon_ds_timeout_spin.setSuffix(" ms")
        endpoint_form.addRow("읽기 제한 시간", self.melon_ds_timeout_spin)
        self.melon_ds_game_code_edit = QLineEdit(self.melon_ds_endpoint_form)
        self.melon_ds_game_code_edit.setObjectName("melonDsGameCode")
        self.melon_ds_game_code_edit.setMaxLength(4)
        self.melon_ds_game_code_edit.setPlaceholderText("예: ADAE")
        self.melon_ds_game_code_edit.setToolTip(
            "ROM 헤더의 4글자 Game Code입니다. 다른 ROM 주소를 잘못 읽지 않도록 확인합니다."
        )
        endpoint_form.addRow("ROM Game Code", self.melon_ds_game_code_edit)
        inspector_layout.addWidget(self.melon_ds_endpoint_form)

        region_title = QLabel("번역 영역", self.inspector)
        region_title.setStyleSheet("font-weight: 700;")
        inspector_layout.addWidget(region_title)
        self.region_list = QListWidget(self.inspector)
        self.region_list.setObjectName("profileRegionList")
        self.region_list.setMinimumHeight(130)
        inspector_layout.addWidget(self.region_list)

        region_buttons = QHBoxLayout()
        self.add_region_button = QPushButton("영역 추가", self.inspector)
        self.add_region_button.setObjectName("addProfileRegionButton")
        self.remove_region_button = QPushButton("선택 영역 삭제", self.inspector)
        self.remove_region_button.setObjectName("removeProfileRegionButton")
        region_buttons.addWidget(self.add_region_button)
        region_buttons.addWidget(self.remove_region_button)
        inspector_layout.addLayout(region_buttons)

        self.region_form = QWidget(self.inspector)
        form = QFormLayout(self.region_form)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)

        self.region_name_edit = QLineEdit(self.region_form)
        self.region_name_edit.setObjectName("regionNameEdit")
        self.region_name_edit.setMaxLength(200)
        form.addRow("영역 이름", self.region_name_edit)

        self.region_type_combo = QComboBox(self.region_form)
        self.region_type_combo.setObjectName("regionTypeCombo")
        for region_type, label in _REGION_TYPE_LABELS.items():
            self.region_type_combo.addItem(label, region_type)
        form.addRow("화면 종류", self.region_type_combo)

        self.enabled_checkbox = QCheckBox("이 영역을 번역에 사용", self.region_form)
        self.enabled_checkbox.setObjectName("regionEnabledCheck")
        form.addRow("사용 여부", self.enabled_checkbox)

        self.default_checkbox = QCheckBox("기본 번역 영역으로 사용", self.region_form)
        self.default_checkbox.setObjectName("regionDefaultCheck")
        form.addRow("기본 영역", self.default_checkbox)

        self.additional_checkbox = QCheckBox(
            "추가 영역으로 저장",
            self.region_form,
        )
        self.additional_checkbox.setObjectName("regionAdditionalCheck")
        form.addRow("추가 영역", self.additional_checkbox)

        self.text_source_combo = QComboBox(self.region_form)
        self.text_source_combo.setObjectName("regionTextSourceCombo")
        for label, source_kind in _TEXT_SOURCE_LABELS:
            self.text_source_combo.addItem(label, source_kind)
        form.addRow("영문 대사 가져오기", self.text_source_combo)

        self.melon_ds_cpu_combo = QComboBox(self.region_form)
        self.melon_ds_cpu_combo.setObjectName("regionMelonDsCpu")
        for label, cpu in _MELONDS_CPU_LABELS:
            self.melon_ds_cpu_combo.addItem(label, cpu)
        form.addRow("melonDS CPU", self.melon_ds_cpu_combo)

        self.melon_ds_address_edit = QLineEdit(self.region_form)
        self.melon_ds_address_edit.setObjectName("regionMelonDsAddress")
        self.melon_ds_address_edit.setPlaceholderText("예: 0x02012340")
        self.melon_ds_address_edit.setToolTip(
            "지원 ROM에서 확인한 대사 버퍼 주소를 입력합니다."
        )
        form.addRow("대사 주소", self.melon_ds_address_edit)

        self.melon_ds_offsets_edit = QLineEdit(self.region_form)
        self.melon_ds_offsets_edit.setObjectName("regionMelonDsOffsets")
        self.melon_ds_offsets_edit.setPlaceholderText("고정 주소면 비움 · 예: 0x10, 0x20")
        form.addRow("포인터 이동값", self.melon_ds_offsets_edit)

        self.melon_ds_max_bytes_spin = QSpinBox(self.region_form)
        self.melon_ds_max_bytes_spin.setObjectName("regionMelonDsMaxBytes")
        self.melon_ds_max_bytes_spin.setRange(1, 512)
        self.melon_ds_max_bytes_spin.setValue(256)
        self.melon_ds_max_bytes_spin.setSuffix(" bytes")
        form.addRow("최대 읽기 크기", self.melon_ds_max_bytes_spin)

        self.melon_ds_decoder_combo = QComboBox(self.region_form)
        self.melon_ds_decoder_combo.setObjectName("regionMelonDsDecoder")
        for label, decoder_id in _MELONDS_DECODER_LABELS:
            self.melon_ds_decoder_combo.addItem(label, decoder_id)
        form.addRow("문자 해석", self.melon_ds_decoder_combo)

        self.melon_ds_terminator_edit = QLineEdit(self.region_form)
        self.melon_ds_terminator_edit.setObjectName("regionMelonDsTerminator")
        self.melon_ds_terminator_edit.setText("00")
        self.melon_ds_terminator_edit.setPlaceholderText("예: 00 또는 0000")
        form.addRow("문장 끝 표시", self.melon_ds_terminator_edit)

        self.melon_ds_fallback_checkbox = QCheckBox(
            "직접 읽기에 실패하면 화면 글자 인식 사용",
            self.region_form,
        )
        self.melon_ds_fallback_checkbox.setObjectName("regionMelonDsFallback")
        self.melon_ds_fallback_checkbox.setChecked(True)
        form.addRow("실패 시 대체", self.melon_ds_fallback_checkbox)

        self.ocr_model_combo = QComboBox(self.region_form)
        self.ocr_model_combo.setObjectName("regionOcrModelCombo")
        for model, label in _OCR_MODEL_LABELS.items():
            self.ocr_model_combo.addItem(label, model)
        form.addRow("글자 인식 방식", self.ocr_model_combo)

        self.scale_spin = QDoubleSpinBox(self.region_form)
        self.scale_spin.setObjectName("regionOcrScale")
        self.scale_spin.setRange(0.25, 8.0)
        self.scale_spin.setDecimals(2)
        self.scale_spin.setSingleStep(0.25)
        self.scale_spin.setSuffix("배")
        form.addRow("글자 확대", self.scale_spin)

        self.grayscale_checkbox = QCheckBox("흑백으로 변환", self.region_form)
        self.grayscale_checkbox.setObjectName("regionOcrGrayscale")
        form.addRow("흑백 변환", self.grayscale_checkbox)

        self.contrast_spin = QDoubleSpinBox(self.region_form)
        self.contrast_spin.setObjectName("regionOcrContrast")
        self.contrast_spin.setRange(0.1, 4.0)
        self.contrast_spin.setDecimals(2)
        self.contrast_spin.setSingleStep(0.1)
        form.addRow("대비", self.contrast_spin)

        self.threshold_spin = QSpinBox(self.region_form)
        self.threshold_spin.setObjectName("regionOcrThreshold")
        self.threshold_spin.setRange(-1, 255)
        self.threshold_spin.setSpecialValueText("사용 안 함")
        form.addRow("밝기 기준", self.threshold_spin)

        self.sharpen_spin = QDoubleSpinBox(self.region_form)
        self.sharpen_spin.setObjectName("regionOcrSharpen")
        self.sharpen_spin.setRange(0.0, 5.0)
        self.sharpen_spin.setDecimals(2)
        self.sharpen_spin.setSingleStep(0.25)
        form.addRow("선명하게", self.sharpen_spin)

        self.confidence_spin = QDoubleSpinBox(self.region_form)
        self.confidence_spin.setObjectName("regionOcrConfidence")
        self.confidence_spin.setRange(0.0, 1.0)
        self.confidence_spin.setDecimals(2)
        self.confidence_spin.setSingleStep(0.05)
        form.addRow("최소 인식 신뢰도", self.confidence_spin)

        self.context_checkbox = QCheckBox(
            "이전 대화를 번역 문맥으로 사용",
            self.region_form,
        )
        self.context_checkbox.setObjectName("regionContextCheck")
        form.addRow("대화 문맥", self.context_checkbox)

        self.overlay_anchor_combo = QComboBox(self.region_form)
        self.overlay_anchor_combo.setObjectName("regionOverlayAnchorCombo")
        for label, anchor in _OVERLAY_ANCHORS:
            self.overlay_anchor_combo.addItem(label, anchor)
        form.addRow("번역 표시 위치", self.overlay_anchor_combo)

        self.coordinates_label = QLabel("", self.region_form)
        self.coordinates_label.setObjectName("regionCoordinates")
        self.coordinates_label.setTextFormat(Qt.TextFormat.PlainText)
        self.coordinates_label.setWordWrap(True)
        form.addRow("영역 좌표", self.coordinates_label)
        inspector_layout.addWidget(self.region_form)

        preview_title = QLabel("대사 읽기 시험 결과", self.inspector)
        preview_title.setStyleSheet("font-weight: 700;")
        inspector_layout.addWidget(preview_title)
        self.ocr_result_label = QLabel("아직 시험하지 않았습니다.", self.inspector)
        self.ocr_result_label.setObjectName("profileOcrResult")
        self.ocr_result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.ocr_result_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.ocr_result_label.setWordWrap(True)
        self.ocr_result_label.setMinimumHeight(70)
        self.ocr_result_label.setStyleSheet(
            "background: #f4f7fb; border: 1px solid #cbd5e1; padding: 7px;"
        )
        inspector_layout.addWidget(self.ocr_result_label)

        preview_buttons = QHBoxLayout()
        self.refresh_capture_button = QPushButton(
            "번역 대상 화면 새로 가져오기",
            self.inspector,
        )
        self.refresh_capture_button.setObjectName("refreshProfileCaptureButton")
        self.ocr_test_button = QPushButton("선택 영역 대사 읽기", self.inspector)
        self.ocr_test_button.setObjectName("testProfileRegionOcrButton")
        self.screen_region_button = QPushButton(
            "실제 번역 대상 창 위에서 영역 지정",
            self.inspector,
        )
        self.screen_region_button.setObjectName("editRegionOnGameButton")
        preview_buttons.addWidget(self.refresh_capture_button)
        preview_buttons.addWidget(self.ocr_test_button)
        inspector_layout.addLayout(preview_buttons)
        inspector_layout.addWidget(self.screen_region_button)
        inspector_layout.addStretch(1)

        inspector_scroll.setWidget(self.inspector)
        splitter.addWidget(inspector_scroll)
        splitter.setSizes([760, 400])
        root_layout.addWidget(splitter, 1)

        self.status_label = QLabel("저장된 설정을 불러오면 편집할 수 있습니다.", self)
        self.status_label.setObjectName("profileEditorStatus")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        root_layout.addWidget(self.status_label)

        footer = QHBoxLayout()
        self.delete_profile_button = QPushButton("이 창 설정 삭제", self)
        self.delete_profile_button.setObjectName("deleteProfileButton")
        self.save_button = QPushButton("저장", self)
        self.save_button.setObjectName("saveProfileButton")
        self.save_button.setDefault(True)
        self.cancel_button = QPushButton("닫기", self)
        self.cancel_button.setObjectName("cancelProfileEditorButton")
        footer.addWidget(self.delete_profile_button)
        footer.addStretch(1)
        footer.addWidget(self.save_button)
        footer.addWidget(self.cancel_button)
        root_layout.addLayout(footer)

        self._bind_controls()
        self._refresh_region_list()
        self._update_action_states()

    @property
    def profile(self) -> GameProfile | None:
        return self._profile

    @property
    def selected_region(self) -> OcrRegion | None:
        region_id = self._selected_region_id()
        return next((region for region in self._regions if region.id == region_id), None)

    def load_profile(
        self,
        profile: GameProfile,
        frame: CapturedFrame | None = None,
        *,
        persisted: bool = True,
    ) -> None:
        if not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        self._profile = profile
        self._persisted = persisted
        self._regions = list(profile.regions)
        self._default_region_id = profile.default_region_id
        self._syncing = True
        try:
            self.profile_name_edit.setText(profile.name)
            self.game_name_label.setText(profile.game_name)
            endpoint = profile.melon_ds_endpoint or MelonDsEndpoint()
            self.melon_ds_arm9_port_spin.setValue(endpoint.arm9_port)
            self.melon_ds_arm7_port_spin.setValue(endpoint.arm7_port)
            self.melon_ds_timeout_spin.setValue(endpoint.timeout_ms)
            self.melon_ds_game_code_edit.setText(
                endpoint.expected_game_identity or ""
            )
            self.auto_translation_checkbox.setChecked(
                profile.auto_translation.enabled
            )
            self.canvas.set_frame(frame)
            self.canvas.set_regions(
                self._regions,
                default_region_id=self._default_region_id,
            )
        finally:
            self._syncing = False
        self._refresh_region_list(select_region_id=profile.default_region_id)
        self.status_label.setText(
            "영역을 선택해 위치와 글자 인식 방식을 조정한 뒤 저장하세요."
        )
        self._update_action_states()

    def show_capture_frame(self, frame: CapturedFrame) -> None:
        if not isinstance(frame, CapturedFrame):
            raise TypeError("frame must be CapturedFrame.")
        self.canvas.set_frame(frame)
        self.status_label.setText("새 번역 대상 화면을 가져왔습니다.")

    def build_profile_snapshot(self) -> GameProfile:
        profile = self._profile
        if profile is None:
            raise ValueError("저장할 창 설정이 없습니다.")
        self._apply_current_controls(strict=True)
        name = self.profile_name_edit.text().strip()
        if not name:
            raise ValueError("설정 이름을 입력해 주세요.")
        if self._default_region_id is None:
            raise ValueError("기본 번역 영역이 필요합니다.")
        uses_melon_ds = any(
            region.text_source.kind is TextSourceKind.MELONDS_GDB
            for region in self._regions
        )
        melon_ds_endpoint = None
        if uses_melon_ds:
            game_code = self.melon_ds_game_code_edit.text().strip().upper()
            if not game_code:
                raise ValueError(
                    "melonDS 직접 읽기를 사용하려면 ROM의 4글자 Game Code를 입력해 주세요."
                )
            melon_ds_endpoint = MelonDsEndpoint(
                arm9_port=self.melon_ds_arm9_port_spin.value(),
                arm7_port=self.melon_ds_arm7_port_spin.value(),
                timeout_ms=self.melon_ds_timeout_spin.value(),
                expected_game_identity=game_code,
            )
        return replace(
            profile,
            name=name,
            default_region_id=self._default_region_id,
            regions=tuple(self._regions),
            melon_ds_endpoint=melon_ds_endpoint,
            auto_translation=AutoTranslationSettings(
                enabled=self.auto_translation_checkbox.isChecked(),
                poll_interval_ms=profile.auto_translation.poll_interval_ms,
                stability_ms=profile.auto_translation.stability_ms,
                max_ocr_interval_ms=profile.auto_translation.max_ocr_interval_ms,
            ),
        )

    def apply_screen_region_rect(
        self,
        region_id: str,
        rect: NormalizedRect,
    ) -> None:
        if not isinstance(region_id, str) or not isinstance(rect, NormalizedRect):
            raise TypeError("region_id and rect are required.")
        region = next((item for item in self._regions if item.id == region_id), None)
        if region is None:
            raise ValueError("화면에서 편집한 영역을 찾을 수 없습니다.")
        updated = replace(region, rect=rect)
        self._replace_region(updated)
        self.canvas.set_regions(
            self._regions,
            default_region_id=self._default_region_id,
        )
        self.canvas.set_selected_region(region_id)
        self._refresh_region_list(select_region_id=region_id)
        self._show_rect_values(rect)
        self.status_label.setText(
            "실제 번역 대상 화면에서 조정한 영역을 반영했습니다. 저장을 눌러 확정하세요."
        )

    def show_ocr_busy(self, busy: bool = True) -> None:
        self._busy = busy
        if busy:
            self.ocr_result_label.setText("선택한 영역에서 영어 문장을 읽고 있습니다…")
            self.status_label.setText("글자 인식 시험을 실행하고 있습니다…")
        self._update_action_states()

    def show_ocr_result(
        self,
        *,
        text: str,
        mean_confidence: float | None = None,
        timing_text: str = "",
    ) -> None:
        self._busy = False
        self.ocr_result_label.setText(text or "읽을 수 있는 문장을 찾지 못했습니다.")
        details: list[str] = []
        if mean_confidence is not None:
            details.append(f"인식 신뢰도 {mean_confidence * 100:.0f}%")
        if timing_text:
            details.append(timing_text)
        suffix = f" · {' · '.join(details)}" if details else ""
        self.status_label.setText(f"글자 인식 시험 완료{suffix}")
        self._update_action_states()

    def show_ocr_error(self, message: str) -> None:
        self._busy = False
        self.ocr_result_label.setText("표시할 글자 인식 결과가 없습니다.")
        self.status_label.setText(message)
        self._update_action_states()

    def show_error(self, message: str) -> None:
        self._busy = False
        self.status_label.setText(message)
        self._update_action_states()

    def show_saved(self) -> None:
        self._persisted = True
        self._busy = False
        self.status_label.setText("창 설정과 번역 영역을 저장했습니다.")
        self._update_action_states()

    def _bind_controls(self) -> None:
        self.region_list.currentItemChanged.connect(self._region_selection_changed)
        self.canvas.region_selected.connect(self._select_region)
        self.canvas.selected_rect_changed.connect(self._canvas_rect_changed)
        self.add_region_button.clicked.connect(self._add_region)
        self.remove_region_button.clicked.connect(self._remove_region)
        self.default_checkbox.toggled.connect(self._default_toggled)

        self.region_name_edit.editingFinished.connect(self._region_fields_changed)
        self.region_type_combo.currentIndexChanged.connect(self._region_fields_changed)
        self.enabled_checkbox.toggled.connect(self._region_fields_changed)
        self.additional_checkbox.toggled.connect(self._region_fields_changed)
        self.text_source_combo.currentIndexChanged.connect(
            self._text_source_fields_changed
        )
        self.melon_ds_cpu_combo.currentIndexChanged.connect(
            self._region_fields_changed
        )
        self.melon_ds_address_edit.editingFinished.connect(
            self._region_fields_changed
        )
        self.melon_ds_offsets_edit.editingFinished.connect(
            self._region_fields_changed
        )
        self.melon_ds_max_bytes_spin.valueChanged.connect(
            self._region_fields_changed
        )
        self.melon_ds_decoder_combo.currentIndexChanged.connect(
            self._decoder_changed
        )
        self.melon_ds_terminator_edit.editingFinished.connect(
            self._region_fields_changed
        )
        self.melon_ds_fallback_checkbox.toggled.connect(
            self._region_fields_changed
        )
        self.ocr_model_combo.currentIndexChanged.connect(self._region_fields_changed)
        self.scale_spin.valueChanged.connect(self._region_fields_changed)
        self.grayscale_checkbox.toggled.connect(self._region_fields_changed)
        self.contrast_spin.valueChanged.connect(self._region_fields_changed)
        self.threshold_spin.valueChanged.connect(self._region_fields_changed)
        self.sharpen_spin.valueChanged.connect(self._region_fields_changed)
        self.confidence_spin.valueChanged.connect(self._region_fields_changed)
        self.context_checkbox.toggled.connect(self._region_fields_changed)
        self.overlay_anchor_combo.currentIndexChanged.connect(self._region_fields_changed)

        self.refresh_capture_button.clicked.connect(self.refresh_capture_requested)
        self.screen_region_button.clicked.connect(self._request_screen_region_edit)
        self.ocr_test_button.clicked.connect(self._request_ocr_test)
        self.save_button.clicked.connect(self._request_save)
        self.delete_profile_button.clicked.connect(self._request_profile_delete)
        self.cancel_button.clicked.connect(self.reject)

    def _selected_region_id(self) -> str | None:
        item = self.region_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return value if isinstance(value, str) else None

    def _refresh_region_list(self, *, select_region_id: str | None = None) -> None:
        target = select_region_id or self._selected_region_id()
        self._syncing = True
        try:
            self.region_list.clear()
            for region in self._regions:
                labels: list[str] = []
                if region.id == self._default_region_id:
                    labels.append("기본")
                elif region.is_additional_target:
                    labels.append("추가 저장")
                if not region.enabled:
                    labels.append("꺼짐")
                suffix = f" · {' · '.join(labels)}" if labels else ""
                item = QListWidgetItem(
                    f"{region.name} · {_REGION_TYPE_LABELS[region.region_type]}{suffix}"
                )
                item.setData(Qt.ItemDataRole.UserRole, region.id)
                self.region_list.addItem(item)
                if region.id == target:
                    self.region_list.setCurrentItem(item)
            if self.region_list.currentItem() is None and self.region_list.count():
                self.region_list.setCurrentRow(0)
        finally:
            self._syncing = False
        self._load_selected_region_controls()
        self.canvas.set_regions(
            self._regions,
            default_region_id=self._default_region_id,
        )
        selected_id = self._selected_region_id()
        self.canvas.set_selected_region(selected_id)
        self._update_action_states()

    def _region_selection_changed(
        self,
        current: QListWidgetItem | None,
        previous: QListWidgetItem | None,
    ) -> None:
        del current, previous
        if self._syncing:
            return
        self._load_selected_region_controls()
        self.canvas.set_selected_region(self._selected_region_id())
        self._update_action_states()

    def _select_region(self, region_id: str) -> None:
        for index in range(self.region_list.count()):
            item = self.region_list.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == region_id:
                self.region_list.setCurrentItem(item)
                return

    def _load_selected_region_controls(self) -> None:
        region = self.selected_region
        self._syncing = True
        try:
            self.region_form.setEnabled(region is not None and not self._busy)
            if region is None:
                self.coordinates_label.clear()
                return
            self.region_name_edit.setText(region.name)
            self._set_combo_data(self.region_type_combo, region.region_type)
            is_default = region.id == self._default_region_id
            self.enabled_checkbox.setChecked(region.enabled)
            self.default_checkbox.setChecked(is_default)
            self.additional_checkbox.setChecked(region.is_additional_target)
            source = region.text_source
            self._set_combo_data(self.text_source_combo, source.kind)
            binding = source.melon_ds or MelonDsMemoryBinding(
                cpu=MelonDsCpu.ARM9,
                address=0x02000000,
                max_bytes=256,
            )
            self._set_combo_data(self.melon_ds_cpu_combo, binding.cpu)
            self.melon_ds_address_edit.setText(f"0x{binding.address:08X}")
            self.melon_ds_offsets_edit.setText(
                ", ".join(f"{offset:+#x}" for offset in binding.pointer_offsets)
            )
            self.melon_ds_max_bytes_spin.setValue(binding.max_bytes)
            self._set_combo_data(
                self.melon_ds_decoder_combo,
                binding.decoder_id,
            )
            self.melon_ds_terminator_edit.setText(binding.terminator.hex().upper())
            self.melon_ds_fallback_checkbox.setChecked(source.fallback_to_ocr)
            self._set_combo_data(self.ocr_model_combo, region.ocr_options.model)
            options = region.ocr_options.preprocess
            self.scale_spin.setValue(options.scale)
            self.grayscale_checkbox.setChecked(options.grayscale)
            self.contrast_spin.setValue(options.contrast)
            self.threshold_spin.setValue(-1 if options.threshold is None else options.threshold)
            self.sharpen_spin.setValue(options.sharpen)
            self.confidence_spin.setValue(region.ocr_options.confidence_threshold)
            self.context_checkbox.setChecked(region.context_enabled)
            self._set_combo_data(self.overlay_anchor_combo, region.overlay_anchor)
            self._show_rect_values(region.rect)
        finally:
            self._syncing = False
        self._update_text_source_controls()
        self._update_action_states()

    @staticmethod
    def _set_combo_data(combo: QComboBox, value: object) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _region_fields_changed(self, *_args: object) -> None:
        if self._syncing:
            return
        self._apply_current_controls(strict=False)

    def _text_source_fields_changed(self, *_args: object) -> None:
        if self._syncing:
            return
        self._apply_current_controls(strict=False)
        self._update_text_source_controls()

    def _decoder_changed(self, *_args: object) -> None:
        if self._syncing:
            return
        decoder_id = str(self.melon_ds_decoder_combo.currentData())
        current = self.melon_ds_terminator_edit.text().strip().replace(" ", "")
        if decoder_id == "utf16le-nul" and current.upper() == "00":
            self.melon_ds_terminator_edit.setText("0000")
        elif decoder_id != "utf16le-nul" and current.upper() == "0000":
            self.melon_ds_terminator_edit.setText("00")
        self._region_fields_changed()

    def _apply_current_controls(self, *, strict: bool) -> None:
        region = self.selected_region
        if region is None:
            return
        name = self.region_name_edit.text().strip()
        if not name:
            if strict:
                raise ValueError("영역 이름을 입력해 주세요.")
            return
        threshold_value = self.threshold_spin.value()
        preprocess = OcrPreprocessOptions(
            scale=self.scale_spin.value(),
            grayscale=self.grayscale_checkbox.isChecked(),
            contrast=self.contrast_spin.value(),
            threshold=None if threshold_value < 0 else threshold_value,
            sharpen=self.sharpen_spin.value(),
        )
        options = OcrRecognitionOptions(
            model=OcrModelVariant(self.ocr_model_combo.currentData()),
            confidence_threshold=self.confidence_spin.value(),
            preprocess=preprocess,
        )
        source_kind = TextSourceKind(self.text_source_combo.currentData())
        try:
            text_source = (
                RegionTextSource()
                if source_kind is TextSourceKind.SCREEN_OCR
                else RegionTextSource(
                    kind=TextSourceKind.MELONDS_GDB,
                    melon_ds=MelonDsMemoryBinding(
                        cpu=MelonDsCpu(self.melon_ds_cpu_combo.currentData()),
                        address=_parse_integer(
                            self.melon_ds_address_edit.text(),
                            "대사 주소",
                        ),
                        pointer_offsets=_parse_pointer_offsets(
                            self.melon_ds_offsets_edit.text()
                        ),
                        max_bytes=self.melon_ds_max_bytes_spin.value(),
                        decoder_id=str(
                            self.melon_ds_decoder_combo.currentData()
                        ),
                        terminator=_parse_hex_bytes(
                            self.melon_ds_terminator_edit.text()
                        ),
                    ),
                    fallback_to_ocr=(
                        self.melon_ds_fallback_checkbox.isChecked()
                    ),
                )
            )
        except (TypeError, ValueError):
            if strict:
                raise
            self._update_text_source_controls()
            return
        is_default = region.id == self._default_region_id
        updated = replace(
            region,
            name=name,
            region_type=RegionType(self.region_type_combo.currentData()),
            enabled=True if is_default else self.enabled_checkbox.isChecked(),
            is_additional_target=(
                False if is_default else self.additional_checkbox.isChecked()
            ),
            ocr_options=options,
            context_enabled=self.context_checkbox.isChecked(),
            overlay_anchor=str(self.overlay_anchor_combo.currentData()),
            text_source=text_source,
        )
        self._replace_region(updated)
        self.canvas.set_regions(
            self._regions,
            default_region_id=self._default_region_id,
        )
        self._update_current_list_label(updated)
        self._update_text_source_controls()

    def _default_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        region = self.selected_region
        if region is None:
            return
        if not checked and region.id == self._default_region_id:
            self._syncing = True
            try:
                self.default_checkbox.setChecked(True)
            finally:
                self._syncing = False
            self.status_label.setText("기본 영역은 항상 하나 필요합니다.")
            return
        if checked and region.id != self._default_region_id:
            self._apply_current_controls(strict=True)
            region = self.selected_region
            if region is None:
                return
            updated = replace(region, enabled=True, is_additional_target=False)
            self._replace_region(updated)
            self._default_region_id = updated.id
            self._refresh_region_list(select_region_id=updated.id)
            self.status_label.setText(
                f"{updated.name} 영역을 기본 번역 영역으로 지정했습니다."
            )

    def _add_region(self) -> None:
        if self._busy or self._profile is None:
            return
        first = not self._regions
        index = len(self._regions) + 1
        if first:
            rect = NormalizedRect(x=0.1, y=0.68, width=0.8, height=0.22)
            region_type = RegionType.DIALOGUE
            name = "기본 대화 영역"
        else:
            offset = min(((index - 2) % 5) * 0.04, 0.16)
            rect = NormalizedRect(
                x=0.15 + offset,
                y=0.15 + offset,
                width=0.5,
                height=0.18,
            )
            region_type = RegionType.CUSTOM
            name = self._unique_region_name(f"번역 영역 {index}")
        region = OcrRegion(
            id=str(uuid4()),
            name=name,
            region_type=region_type,
            rect=rect,
            enabled=True,
            is_additional_target=False,
            ocr_options=OcrRecognitionOptions(
                model=OcrModelVariant.TINY,
                confidence_threshold=0.5,
                preprocess=OcrPreprocessOptions(
                    scale=1.5,
                    grayscale=False,
                ),
            ),
            context_enabled=region_type is RegionType.DIALOGUE,
            overlay_anchor="AUTO",
        )
        self._regions.append(region)
        if first:
            self._default_region_id = region.id
        self._refresh_region_list(select_region_id=region.id)

    def _unique_region_name(self, preferred: str) -> str:
        existing = {region.name.casefold() for region in self._regions}
        if preferred.casefold() not in existing:
            return preferred
        suffix = 2
        while f"{preferred} {suffix}".casefold() in existing:
            suffix += 1
        return f"{preferred} {suffix}"

    def _remove_region(self) -> None:
        region = self.selected_region
        if region is None or self._busy:
            return
        if region.id == self._default_region_id:
            self.status_label.setText(
                "기본 영역은 삭제할 수 없습니다. 다른 영역을 기본으로 지정한 뒤 삭제하세요."
            )
            return
        self._regions = [item for item in self._regions if item.id != region.id]
        self._refresh_region_list()

    def _canvas_rect_changed(self, rect: object) -> None:
        if self._syncing or not isinstance(rect, NormalizedRect):
            return
        region = self.selected_region
        if region is None:
            return
        updated = replace(region, rect=rect)
        self._replace_region(updated)
        self._show_rect_values(rect)

    def _replace_region(self, updated: OcrRegion) -> None:
        self._regions = [
            updated if region.id == updated.id else region for region in self._regions
        ]

    def _show_rect_values(self, rect: NormalizedRect) -> None:
        self.coordinates_label.setText(
            f"왼쪽 {rect.x:.3f} · 위 {rect.y:.3f} · "
            f"너비 {rect.width:.3f} · 높이 {rect.height:.3f}"
        )

    def _update_text_source_controls(self) -> None:
        has_profile = self._profile is not None
        has_region = self.selected_region is not None
        selected_data = self.text_source_combo.currentData()
        selected_kind = (
            TextSourceKind(selected_data) if selected_data is not None else None
        )
        region_uses_melon_ds = (
            has_region and selected_kind is TextSourceKind.MELONDS_GDB
        )
        any_region_uses_melon_ds = region_uses_melon_ds or any(
            region.text_source.kind is TextSourceKind.MELONDS_GDB
            for region in self._regions
        )
        enabled = has_region and region_uses_melon_ds and not self._busy
        for control in (
            self.melon_ds_cpu_combo,
            self.melon_ds_address_edit,
            self.melon_ds_offsets_edit,
            self.melon_ds_max_bytes_spin,
            self.melon_ds_decoder_combo,
            self.melon_ds_terminator_edit,
            self.melon_ds_fallback_checkbox,
        ):
            control.setEnabled(enabled)
        self.melon_ds_endpoint_form.setEnabled(
            has_profile and any_region_uses_melon_ds and not self._busy
        )
        self.melon_ds_warning_label.setVisible(any_region_uses_melon_ds)
        self.melon_ds_endpoint_form.setVisible(any_region_uses_melon_ds)
        self.ocr_test_button.setText(
            "선택 영역 대사 직접 읽기"
            if region_uses_melon_ds
            else "선택 영역 글자 읽기"
        )

    def _update_current_list_label(self, region: OcrRegion) -> None:
        item = self.region_list.currentItem()
        if item is None:
            return
        labels: list[str] = []
        if region.id == self._default_region_id:
            labels.append("기본")
        elif region.is_additional_target:
            labels.append("추가 저장")
        if not region.enabled:
            labels.append("꺼짐")
        suffix = f" · {' · '.join(labels)}" if labels else ""
        item.setText(f"{region.name} · {_REGION_TYPE_LABELS[region.region_type]}{suffix}")

    def _request_ocr_test(self) -> None:
        if self._busy:
            return
        try:
            self._apply_current_controls(strict=True)
        except (TypeError, ValueError) as error:
            self.show_error(str(error))
            return
        region = self.selected_region
        if region is not None:
            try:
                profile = self.build_profile_snapshot()
                snapshot_region = profile.region(region.id)
                if snapshot_region is None:
                    raise ValueError("선택한 영역을 찾지 못했습니다.")
                request = ProfileRegionTestRequest(profile, snapshot_region)
            except (TypeError, ValueError) as error:
                self.show_error(str(error))
                return
            self.ocr_test_requested.emit(request)

    def _request_screen_region_edit(self) -> None:
        if self._busy:
            return
        self._apply_current_controls(strict=False)
        profile = self._profile
        region = self.selected_region
        if profile is None or region is None:
            self.show_error("번역 대상 화면에서 조정할 영역을 먼저 선택해 주세요.")
            return
        self.screen_region_requested.emit(
            ProfileScreenRegionEditRequest(
                profile_id=profile.id,
                profile_updated_at=profile.updated_at,
                region_id=region.id,
                rect=region.rect,
            )
        )

    def _request_save(self) -> None:
        if self._busy:
            return
        try:
            snapshot = self.build_profile_snapshot()
        except (TypeError, ValueError) as error:
            self.show_error(str(error))
            return
        self.save_requested.emit(snapshot)

    def _request_profile_delete(self) -> None:
        if self._busy or self._profile is None or not self._persisted:
            return
        answer = QMessageBox.question(
            self,
            "창 설정 삭제",
            "이 창 설정과 저장된 번역 영역을 삭제할까요?\n"
            "삭제한 설정은 복구할 수 없습니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_requested.emit(self._profile.id)

    def _update_action_states(self) -> None:
        has_profile = self._profile is not None
        region = self.selected_region
        has_region = region is not None
        is_default = has_region and region.id == self._default_region_id

        self.profile_name_edit.setEnabled(has_profile and not self._busy)
        self.auto_translation_checkbox.setEnabled(has_profile and not self._busy)
        self.region_list.setEnabled(has_profile and not self._busy)
        self.canvas.setEnabled(has_profile and not self._busy)
        self.region_form.setEnabled(has_region and not self._busy)
        self.add_region_button.setEnabled(has_profile and not self._busy)
        self.remove_region_button.setEnabled(has_region and not is_default and not self._busy)
        self.enabled_checkbox.setEnabled(has_region and not is_default and not self._busy)
        self.default_checkbox.setEnabled(has_region and not is_default and not self._busy)
        self.additional_checkbox.setEnabled(has_region and not is_default and not self._busy)
        self.refresh_capture_button.setEnabled(has_profile and not self._busy)
        self.ocr_test_button.setEnabled(has_region and not self._busy)
        self.screen_region_button.setEnabled(has_region and not self._busy)
        self.save_button.setEnabled(has_profile and not self._busy)
        self.delete_profile_button.setEnabled(
            has_profile and self._persisted and not self._busy
        )
        self.text_source_combo.setEnabled(has_region and not self._busy)
        self._update_text_source_controls()


__all__ = [
    "ProfileEditorDialog",
    "ProfileRegionTestRequest",
    "ProfileScreenRegionEditRequest",
]
