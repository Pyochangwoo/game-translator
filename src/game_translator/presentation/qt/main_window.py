from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent, QImage, QImageReader, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from game_translator.domain.models import (
    CapabilityReport,
    CapturedFrame,
    GameWindow,
    PixelFormat,
)
from game_translator.domain.overlay import OverlayMode
from game_translator.domain.profile import GameProfile
from game_translator.infrastructure.config import AiSettings
from game_translator.presentation.qt.ai_settings_dialog import AiSettingsDialog
from game_translator.presentation.qt.hotkey_settings_dialog import HotkeySettingsDialog
from game_translator.presentation.qt.inplace_translation_overlay import (
    InPlaceTranslationOverlayWindow,
)
from game_translator.presentation.qt.learning_dashboard import LearningDashboardWidget
from game_translator.presentation.qt.profile_editor_dialog import ProfileEditorDialog
from game_translator.presentation.qt.region_selector_overlay import (
    RegionSelectorOverlay,
    ShortcutHelpOverlay,
)
from game_translator.presentation.qt.screen_region_editor import (
    ScreenRegionEditorOverlay,
)
from game_translator.presentation.qt.translation_overlay import (
    OverlayWindowStyleAdapter,
    TranslationOverlayWindow,
)
from game_translator.presentation.qt.translation_settings_dialog import (
    TranslationSettingsDialog,
)

_PROFILE_PREVIEW_MAX_SIZE = (1280, 720)
_CARD_OVERLAY_EDIT_TOOLTIP = (
    "카드형 번역창 전용 · Ctrl+Alt+Shift+M. 가운데 드래그로 이동하고 "
    "테두리·모서리 드래그로 크기를 조절합니다. 편집 중 포인터는 게임으로 "
    "통과하지 않습니다."
)
_INPLACE_POSITION_TOOLTIP = (
    "원문 교체 위치는 창별 번역 영역의 기본 대사 영역에서 조절합니다."
)


class MainWindow(QMainWindow):
    def __init__(
        self,
        capabilities: CapabilityReport,
        *,
        minimize_to_tray: bool,
        ai_settings: AiSettings | None = None,
        bundled_local_available: bool = False,
        translation_available: bool = False,
        translation_unavailable_reason: str = "OCR와 AI 서버 설정이 필요합니다.",
        overlay_style_adapter: OverlayWindowStyleAdapter | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._minimize_to_tray = minimize_to_tray
        self._window_detection_available = capabilities.window_detection.available
        self._capture_available = capabilities.capture.available
        self._connected_window: GameWindow | None = None
        self._window_scan_busy = False
        self._capture_busy = False
        self._ai_probe_busy = False
        self._translation_busy = False
        self._profile_busy = False
        self._overlay_available = False
        self._overlay_mode: OverlayMode | None = None
        self._inplace_translation_available = overlay_style_adapter is not None
        self._region_selector_available = False
        self._shortcut_help_available = False
        self._active_profile: GameProfile | None = None
        self._confirmed_translation: tuple[str, str, str] | None = None
        self._saved_profiles: dict[str, GameProfile] = {}
        self._profile_preview_paths: dict[str, str] = {}
        self._selected_profile_preview = QPixmap()
        self._delete_saved_profile_callback: Callable[[str], None] | None = None
        self._translation_available = translation_available
        self._translation_unavailable_reason = translation_unavailable_reason
        self._tray_available = False
        self._on_close: Callable[[], None] | None = None
        self.ai_settings_dialog = AiSettingsDialog(
            ai_settings or AiSettings(),
            self,
            bundled_local_available=bundled_local_available,
        )
        self.hotkey_settings_dialog = HotkeySettingsDialog(self)
        self.profile_editor_dialog = ProfileEditorDialog(self)
        self.translation_settings_dialog = TranslationSettingsDialog(
            self,
            bundled_local_available=bundled_local_available,
        )
        self.translation_overlay = TranslationOverlayWindow(
            overlay_style_adapter,
            self,
        )
        self.inplace_translation_overlay = InPlaceTranslationOverlayWindow(
            overlay_style_adapter,
            self,
        )
        self.region_selector_overlay = RegionSelectorOverlay(
            overlay_style_adapter,
            self,
        )
        self.shortcut_help_overlay = ShortcutHelpOverlay(
            overlay_style_adapter,
            self,
        )
        self.screen_region_editor = ScreenRegionEditorOverlay(self)

        self.setWindowTitle("Game Translator")
        self.resize(800, 720)

        root = QWidget(self)
        layout = QVBoxLayout(root)
        title = QLabel("실시간 OCR 번역·영어 학습", root)
        title.setObjectName("appTitle")
        title.setStyleSheet("font-size: 22px; font-weight: 700;")
        layout.addWidget(title)

        self.feature_tabs = QTabWidget(root)
        self.feature_tabs.setObjectName("mainFeatureTabs")
        self.feature_tabs.setAccessibleName("주요 기능")
        self.feature_tabs.setDocumentMode(True)
        layout.addWidget(self.feature_tabs, 1)

        connection_tab = QWidget(self.feature_tabs)
        connection_tab.setObjectName("gameConnectionTab")
        connection_layout = QVBoxLayout(connection_tab)
        self.feature_tabs.addTab(connection_tab, "번역 대상 창 연결·캡처")

        self.status_label = QLabel("번역 대상 창 연결 대기", connection_tab)
        self.status_label.setObjectName("gameStatus")
        self.status_label.setWordWrap(True)
        connection_layout.addWidget(self.status_label)

        self.window_selector = QComboBox(connection_tab)
        self.window_selector.setObjectName("gameWindowSelector")
        self.window_selector.setAccessibleName("연결할 번역 대상 창")
        self.window_selector.setVisible(False)
        connection_layout.addWidget(self.window_selector)

        native_reason = capabilities.window_detection.reason
        self.capability_label = QLabel(
            "Windows 기능 준비됨" if capabilities.window_detection.available else native_reason,
            connection_tab,
        )
        self.capability_label.setTextFormat(Qt.TextFormat.PlainText)
        self.capability_label.setWordWrap(True)
        connection_layout.addWidget(self.capability_label)

        connection_actions = QHBoxLayout()
        self.find_game_button = QPushButton("번역 창 찾기", connection_tab)
        self.connect_game_button = QPushButton("선택한 창 연결", connection_tab)
        self.capture_test_button = QPushButton("캡처 테스트", connection_tab)
        self.find_game_button.setEnabled(capabilities.window_detection.available)
        self.connect_game_button.setVisible(False)
        self.capture_test_button.setEnabled(False)
        if capabilities.capture.available:
            self.capture_test_button.setToolTip(
                "연결된 번역 대상 창의 Client Area를 캡처합니다."
            )
        else:
            self.capture_test_button.setToolTip(
                capabilities.capture.reason or "화면 캡처를 사용할 수 없습니다."
            )
        connection_actions.addWidget(self.find_game_button)
        connection_actions.addWidget(self.connect_game_button)
        connection_actions.addWidget(self.capture_test_button)
        connection_actions.addStretch(1)
        connection_layout.addLayout(connection_actions)

        self.capture_preview_label = QLabel("캡처 미리보기", connection_tab)
        self.capture_preview_label.setObjectName("capturePreview")
        self.capture_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.capture_preview_label.setMinimumHeight(220)
        # A QLabel normally reports its pixmap's native size as its size hint.
        # Ignoring that hint prevents repeated high-resolution previews from
        # feeding back into the top-level window geometry and growing it.
        self.capture_preview_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Expanding,
        )
        self.capture_preview_label.setStyleSheet(
            "background: #17191d; color: #e2e8f0; "
            "border: 1px solid #3b4048; padding: 6px;"
        )
        connection_layout.addWidget(self.capture_preview_label, 1)

        self.capture_status_label = QLabel(
            "번역 대상 창을 연결하면 캡처 테스트를 시작할 수 있습니다.",
            connection_tab,
        )
        self.capture_status_label.setObjectName("captureStatus")
        self.capture_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.capture_status_label.setWordWrap(True)
        connection_layout.addWidget(self.capture_status_label)

        translation_tab = QWidget(self.feature_tabs)
        translation_tab.setObjectName("translationOverlayTab")
        translation_layout = QVBoxLayout(translation_tab)
        self.feature_tabs.addTab(translation_tab, "번역·오버레이")

        translation_actions = QHBoxLayout()
        self.translate_test_button = QPushButton(
            "전체 Client 번역 테스트",
            translation_tab,
        )
        self.cancel_translation_button = QPushButton("번역 취소", translation_tab)
        self.region_selector_button = QPushButton("번역 영역 선택", translation_tab)
        self.region_selector_button.setObjectName("openRegionSelectorButton")
        self.translate_test_button.setEnabled(False)
        self.translate_test_button.setToolTip(
            "" if translation_available else translation_unavailable_reason
        )
        self.cancel_translation_button.setEnabled(False)
        self.region_selector_button.setEnabled(False)
        translation_actions.addWidget(self.translate_test_button)
        translation_actions.addWidget(self.cancel_translation_button)
        translation_actions.addWidget(self.region_selector_button)
        translation_actions.addStretch(1)
        translation_layout.addLayout(translation_actions)

        self.auto_translation_status_label = QLabel(
            "자동 번역: 창별 번역 영역 설정에서 켤 수 있습니다.",
            translation_tab,
        )
        self.auto_translation_status_label.setObjectName("autoTranslationStatus")
        self.auto_translation_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.auto_translation_status_label.setWordWrap(True)
        self.auto_translation_status_label.setStyleSheet(
            "background: #eff6ff; color: #1e3a8a; "
            "border: 1px solid #bfdbfe; padding: 6px;"
        )
        translation_layout.addWidget(self.auto_translation_status_label)

        overlay_actions = QHBoxLayout()
        self.overlay_toggle_button = QPushButton(
            "번역 화면 표시/숨기기",
            translation_tab,
        )
        self.overlay_toggle_button.setObjectName("toggleTranslationOverlayButton")
        self.overlay_edit_button = QPushButton(
            "카드 번역창 위치·크기 조절",
            translation_tab,
        )
        self.overlay_edit_button.setObjectName("editTranslationOverlayButton")
        self.overlay_edit_button.setToolTip(_CARD_OVERLAY_EDIT_TOOLTIP)
        self.overlay_toggle_button.setEnabled(False)
        self.overlay_edit_button.setEnabled(False)
        overlay_actions.addWidget(self.overlay_toggle_button)
        overlay_actions.addWidget(self.overlay_edit_button)
        overlay_actions.addStretch(1)
        translation_layout.addLayout(overlay_actions)

        self.overlay_status_label = QLabel(
            "카드형 번역창: 저장된 창 Profile과 연결을 기다리고 있습니다.",
            translation_tab,
        )
        self.overlay_status_label.setObjectName("translationOverlayStatus")
        self.overlay_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.overlay_status_label.setWordWrap(True)
        self.overlay_status_label.setStyleSheet(
            "background: #f1f5f9; color: #334155; "
            "border: 1px solid #cbd5e1; padding: 6px;"
        )
        translation_layout.addWidget(self.overlay_status_label)

        self.inplace_translation_toggle = QPushButton(
            "대사칸 원문 교체 (실험)",
            translation_tab,
        )
        self.inplace_translation_toggle.setObjectName("inplaceTranslationToggle")
        self.inplace_translation_toggle.setCheckable(True)
        self.inplace_translation_toggle.setChecked(False)
        self.inplace_translation_toggle.setEnabled(False)
        self.inplace_translation_toggle.setToolTip(
            "자동 번역의 OCR 대사만 원래 대사칸 위에 표시합니다. "
            "복원에 실패하면 기존 카드 화면을 사용합니다. "
            f"{_INPLACE_POSITION_TOOLTIP}"
        )
        translation_layout.addWidget(self.inplace_translation_toggle)

        self.selector_status_label = QLabel(
            "현재 창 Profile과 단축키가 준비되면 영역 선택과 도움말을 사용할 수 있습니다.",
            translation_tab,
        )
        self.selector_status_label.setObjectName("selectorStatus")
        self.selector_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.selector_status_label.setWordWrap(True)
        translation_layout.addWidget(self.selector_status_label)

        self.translation_scope_label = QLabel(
            "Phase 6 전체 Client 번역 테스트 · 저장된 창 영역/Overlay 아님",
            translation_tab,
        )
        self.translation_scope_label.setObjectName("translationScope")
        self.translation_scope_label.setStyleSheet(
            "font-weight: 700; color: #854d0e; background: #fefce8; "
            "border: 1px solid #fde68a; padding: 6px;"
        )
        self.translation_scope_label.setWordWrap(True)
        translation_layout.addWidget(self.translation_scope_label)

        self.translation_status_label = QLabel(
            "번역 대상 창을 연결하고 AI 서버를 준비하면 번역 테스트를 실행할 수 있습니다.",
            translation_tab,
        )
        self.translation_status_label.setObjectName("translationStatus")
        self.translation_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.translation_status_label.setWordWrap(True)
        translation_layout.addWidget(self.translation_status_label)

        source_title = QLabel("읽은 영어", translation_tab)
        source_title.setStyleSheet("font-weight: 700;")
        translation_layout.addWidget(source_title)
        self.source_preview_label = QLabel(
            "아직 읽은 문장이 없습니다.",
            translation_tab,
        )
        self.source_preview_label.setObjectName("sourcePreview")
        self.source_preview_label.setTextFormat(Qt.TextFormat.PlainText)
        self.source_preview_label.setWordWrap(True)
        self.source_preview_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.source_preview_label.setStyleSheet(
            "background: #f8fafc; color: #0f172a; "
            "border: 1px solid #cbd5e1; padding: 8px;"
        )
        translation_layout.addWidget(self.source_preview_label, 1)

        translation_title = QLabel("한국어 번역", translation_tab)
        translation_title.setStyleSheet("font-weight: 700;")
        translation_layout.addWidget(translation_title)
        self.translation_preview_label = QLabel(
            "아직 번역 결과가 없습니다.",
            translation_tab,
        )
        self.translation_preview_label.setObjectName("translationPreview")
        self.translation_preview_label.setTextFormat(Qt.TextFormat.PlainText)
        self.translation_preview_label.setWordWrap(True)
        self.translation_preview_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.translation_preview_label.setStyleSheet(
            "background: #ffffff; color: #0f172a; "
            "border: 1px solid #94a3b8; padding: 8px; font-weight: 600;"
        )
        translation_layout.addWidget(self.translation_preview_label, 1)

        self.translation_timing_label = QLabel("", translation_tab)
        self.translation_timing_label.setObjectName("translationTiming")
        self.translation_timing_label.setTextFormat(Qt.TextFormat.PlainText)
        self.translation_timing_label.setWordWrap(True)
        translation_layout.addWidget(self.translation_timing_label)

        regions_tab = QWidget(self.feature_tabs)
        regions_tab.setObjectName("gameRegionsTab")
        regions_layout = QVBoxLayout(regions_tab)
        self.feature_tabs.addTab(regions_tab, "창별 번역 영역")

        regions_intro = QLabel(
            "창별로 대화문·선택지·전투 화면의 번역 영역을 저장합니다.",
            regions_tab,
        )
        regions_intro.setObjectName("profileIntro")
        regions_intro.setTextFormat(Qt.TextFormat.PlainText)
        regions_intro.setWordWrap(True)
        regions_layout.addWidget(regions_intro)

        self.saved_profiles_label = QLabel(
            "저장된 창 설정: 없음",
            regions_tab,
        )
        self.saved_profiles_label.setObjectName("savedProfilesSummary")
        self.saved_profiles_label.setTextFormat(Qt.TextFormat.PlainText)
        self.saved_profiles_label.setWordWrap(False)
        self.saved_profiles_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.saved_profiles_label.setStyleSheet(
            "background: #f8fafc; color: #0f172a; "
            "border: 1px solid #cbd5e1; padding: 8px;"
        )
        regions_layout.addWidget(self.saved_profiles_label)

        profiles_splitter = QSplitter(Qt.Orientation.Horizontal, regions_tab)
        profiles_splitter.setObjectName("savedProfilesSplitter")

        self.saved_profiles_list = QListWidget(profiles_splitter)
        self.saved_profiles_list.setObjectName("savedProfilesList")
        self.saved_profiles_list.setAccessibleName("저장된 창 설정 전체 목록")
        self.saved_profiles_list.setMinimumWidth(250)
        self.saved_profiles_list.setMinimumHeight(240)
        self.saved_profiles_list.setWordWrap(False)
        self.saved_profiles_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.saved_profiles_list.currentItemChanged.connect(
            self._saved_profile_selection_changed
        )

        preview_panel = QWidget(profiles_splitter)
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(8, 0, 0, 0)
        preview_title = QLabel("저장된 창 예시 화면", preview_panel)
        preview_title.setStyleSheet("font-weight: 700;")
        preview_layout.addWidget(preview_title)
        self.profile_preview_label = QLabel(
            "목록에서 설정을 선택하세요.",
            preview_panel,
        )
        self.profile_preview_label.setObjectName("savedProfilePreview")
        self.profile_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.profile_preview_label.setMinimumSize(300, 210)
        self.profile_preview_label.setSizePolicy(
            QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Expanding,
        )
        self.profile_preview_label.setStyleSheet(
            "background: #0f172a; color: #e2e8f0; "
            "border: 1px solid #64748b; padding: 6px;"
        )
        preview_layout.addWidget(self.profile_preview_label, 1)
        self.profile_preview_details_label = QLabel("", preview_panel)
        self.profile_preview_details_label.setObjectName(
            "savedProfilePreviewDetails"
        )
        self.profile_preview_details_label.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_preview_details_label.setWordWrap(True)
        preview_layout.addWidget(self.profile_preview_details_label)

        profiles_splitter.addWidget(self.saved_profiles_list)
        profiles_splitter.addWidget(preview_panel)
        profiles_splitter.setStretchFactor(0, 1)
        profiles_splitter.setStretchFactor(1, 2)
        regions_layout.addWidget(profiles_splitter, 1)

        profile_actions = QHBoxLayout()
        self.profile_editor_button = QPushButton("창별 영역 설정", regions_tab)
        self.profile_editor_button.setEnabled(False)
        profile_actions.addWidget(self.profile_editor_button)
        self.delete_saved_profile_button = QPushButton(
            "선택한 설정 삭제",
            regions_tab,
        )
        self.delete_saved_profile_button.setObjectName("deleteSavedProfileButton")
        self.delete_saved_profile_button.setEnabled(False)
        self.delete_saved_profile_button.clicked.connect(
            self._request_selected_profile_delete
        )
        profile_actions.addWidget(self.delete_saved_profile_button)
        profile_actions.addStretch(1)
        regions_layout.addLayout(profile_actions)

        self.profile_status_label = QLabel(
            "저장된 창 Profile이 없습니다. 번역 대상 창을 연결한 뒤 영역을 설정할 수 있습니다.",
            regions_tab,
        )
        self.profile_status_label.setObjectName("profileStatus")
        self.profile_status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.profile_status_label.setWordWrap(True)
        regions_layout.addWidget(self.profile_status_label)
        regions_layout.addStretch(1)

        self.learning_dashboard = LearningDashboardWidget(parent=self.feature_tabs)
        self.feature_tabs.addTab(self.learning_dashboard, "학습 기록")

        settings_tab = QWidget(self.feature_tabs)
        settings_tab.setObjectName("aiHotkeySettingsTab")
        settings_layout = QVBoxLayout(settings_tab)
        self.feature_tabs.addTab(settings_tab, "AI·단축키 설정")

        settings_intro = QLabel(
            "번역 AI 서버와 번역 대상 창에서 사용할 단축키를 관리합니다.",
            settings_tab,
        )
        settings_intro.setObjectName("settingsIntro")
        settings_intro.setTextFormat(Qt.TextFormat.PlainText)
        settings_intro.setWordWrap(True)
        settings_layout.addWidget(settings_intro)

        settings_actions = QHBoxLayout()
        self.settings_button = QPushButton("AI 서버 설정", settings_tab)
        self.profile_translation_settings_button = QPushButton(
            "Profile별 AI · Prompt · 용어집",
            settings_tab,
        )
        self.profile_translation_settings_button.setObjectName(
            "openProfileTranslationSettings"
        )
        self.profile_translation_settings_button.setEnabled(False)
        self.hotkey_settings_button = QPushButton("단축키 설정", settings_tab)
        self.shortcut_help_button = QPushButton("단축키 도움말", settings_tab)
        self.shortcut_help_button.setObjectName("showShortcutHelpButton")
        self.shortcut_help_button.setEnabled(False)
        settings_actions.addWidget(self.settings_button)
        settings_actions.addWidget(self.profile_translation_settings_button)
        settings_actions.addWidget(self.hotkey_settings_button)
        settings_actions.addWidget(self.shortcut_help_button)
        settings_actions.addStretch(1)
        settings_layout.addLayout(settings_actions)
        settings_layout.addStretch(1)

        phase = QLabel(
            "현재 정식 단계: Phase 0 Gate 대기 · Phase 17 Dashboard Generic 구현 완료",
            root,
        )
        phase.setObjectName("phaseStatus")
        phase.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(phase)
        self.setCentralWidget(root)

    def bind_find_game(self, callback: Callable[[], None]) -> None:
        self.find_game_button.clicked.connect(callback)

    def bind_connect_game(self, callback: Callable[[], None]) -> None:
        self.connect_game_button.clicked.connect(callback)

    def bind_capture_test(self, callback: Callable[[], None]) -> None:
        self.capture_test_button.clicked.connect(callback)

    def bind_translate_test(self, callback: Callable[[], None]) -> None:
        self.translate_test_button.clicked.connect(callback)

    def bind_open_profile_editor(self, callback: Callable[[], None]) -> None:
        self.profile_editor_button.clicked.connect(callback)

    def bind_delete_saved_profile(
        self,
        callback: Callable[[str], None],
    ) -> None:
        if not callable(callback):
            raise TypeError("callback must be callable.")
        self._delete_saved_profile_callback = callback
        self._update_action_states()

    def bind_cancel_translation(self, callback: Callable[[], None]) -> None:
        self.cancel_translation_button.clicked.connect(callback)

    def bind_open_settings(self, callback: Callable[[], None]) -> None:
        self.settings_button.clicked.connect(callback)

    def bind_open_hotkey_settings(self, callback: Callable[[], None]) -> None:
        self.hotkey_settings_button.clicked.connect(callback)

    def bind_open_profile_translation_settings(
        self,
        callback: Callable[[], None],
    ) -> None:
        self.profile_translation_settings_button.clicked.connect(callback)

    def bind_toggle_overlay(self, callback: Callable[[], None]) -> None:
        self.overlay_toggle_button.clicked.connect(callback)

    def bind_edit_overlay(self, callback: Callable[[], None]) -> None:
        self.overlay_edit_button.clicked.connect(callback)

    def bind_toggle_inplace_translation(
        self,
        callback: Callable[[bool], None],
    ) -> None:
        self.inplace_translation_toggle.toggled.connect(callback)

    def set_inplace_translation_checked(self, checked: bool) -> None:
        if not isinstance(checked, bool):
            raise TypeError("checked must be a boolean.")
        previous = self.inplace_translation_toggle.blockSignals(True)
        try:
            self.inplace_translation_toggle.setChecked(checked)
        finally:
            self.inplace_translation_toggle.blockSignals(previous)

    def bind_open_region_selector(self, callback: Callable[[], None]) -> None:
        self.region_selector_button.clicked.connect(callback)

    def bind_show_shortcut_help(self, callback: Callable[[], None]) -> None:
        self.shortcut_help_button.clicked.connect(callback)

    def show_ai_settings(self) -> None:
        self.ai_settings_dialog.show()
        self.ai_settings_dialog.raise_()
        self.ai_settings_dialog.activateWindow()

    def show_hotkey_settings(self) -> None:
        self.hotkey_settings_dialog.show()
        self.hotkey_settings_dialog.raise_()
        self.hotkey_settings_dialog.activateWindow()

    def show_profile_translation_settings(self) -> None:
        self.translation_settings_dialog.show()
        self.translation_settings_dialog.raise_()
        self.translation_settings_dialog.activateWindow()

    def set_window_scan_busy(self, busy: bool, *, announce: bool = True) -> None:
        self._window_scan_busy = busy
        self._update_action_states()
        if busy and announce:
            self.status_label.setText("번역 대상 창을 검색하고 있습니다…")

    def set_capture_busy(self, busy: bool) -> None:
        self._capture_busy = busy
        self._update_action_states()
        if busy:
            self.capture_status_label.setText(
                "번역 대상 창 Client Area를 캡처하고 있습니다…"
            )

    def set_ai_probe_busy(self, busy: bool) -> None:
        self._ai_probe_busy = busy
        self.ai_settings_dialog.set_probe_busy(busy)
        self._update_action_states()

    def set_translation_available(self, available: bool, *, reason: str = "") -> None:
        self._translation_available = available
        self._translation_unavailable_reason = reason
        self.translate_test_button.setToolTip("" if available else reason)
        self._update_action_states()

    def set_translation_busy(self, busy: bool, *, scope_name: str | None = None) -> None:
        if scope_name is not None and (
            not isinstance(scope_name, str) or not scope_name.strip()
        ):
            raise ValueError("scope_name must be non-empty text or None.")
        self._translation_busy = busy
        self._update_action_states()
        if busy:
            scope = scope_name or (
                "전체 Client"
                if self._active_profile is None
                else self._active_profile.default_region.name
            )
            if self._confirmed_translation is None:
                self.source_preview_label.setText("영어 문장을 읽고 있습니다…")
                self.translation_preview_label.setText(
                    "번역 응답을 기다리고 있습니다…"
                )
                self.translation_timing_label.clear()
                suffix = ""
            else:
                self._restore_confirmed_translation()
                suffix = " · 이전 확정 번역을 유지합니다."
            self.translation_status_label.setText(
                f"{scope} 영역을 캡처해 OCR과 번역을 백그라운드에서 실행하고 있습니다…"
                f"{suffix}"
            )

    def set_overlay_available(self, available: bool, *, reason: str = "") -> None:
        if not isinstance(available, bool):
            raise TypeError("available must be a boolean.")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string.")
        self._overlay_available = available
        if not available:
            self._overlay_mode = None
            self.overlay_status_label.setText(
                reason or "번역 화면을 사용할 수 없습니다."
            )
            self._update_overlay_action_labels()
        self.overlay_toggle_button.setToolTip("" if available else reason)
        self.overlay_edit_button.setToolTip(
            _CARD_OVERLAY_EDIT_TOOLTIP if available else reason
        )
        self._update_action_states()

    def set_overlay_mode(self, mode: OverlayMode | None) -> None:
        if mode is not None and not isinstance(mode, OverlayMode):
            raise TypeError("mode must be OverlayMode or None.")
        self._overlay_mode = mode
        self._update_overlay_action_labels()
        if mode is OverlayMode.DISABLED:
            self.overlay_status_label.setText(
                "카드형 번역창: 꺼짐 · 표시 또는 위치·크기 조절로 다시 켤 수 있습니다."
            )
        elif mode is OverlayMode.HIDDEN:
            self.overlay_status_label.setText("카드형 번역창: 숨김")
        elif mode is OverlayMode.VISIBLE:
            self.overlay_status_label.setText(
                "카드형 번역창: 표시 준비됨 · 다음 번역 결과부터 게임 위에 표시됩니다."
            )
        elif mode is OverlayMode.INTERACTIVE:
            self.overlay_status_label.setText(
                "카드형 번역창: 학습 항목을 선택할 수 있습니다."
            )
        elif mode is OverlayMode.EDITING:
            self.overlay_status_label.setText(
                "카드형 번역창 조절 중 · 가운데 드래그: 이동 · 테두리·모서리: "
                "크기 조절 · 편집 중 포인터는 게임으로 통과하지 않습니다."
            )

    def _update_overlay_action_labels(self) -> None:
        visible = self._overlay_mode in {
            OverlayMode.VISIBLE,
            OverlayMode.INTERACTIVE,
            OverlayMode.EDITING,
        }
        self.overlay_toggle_button.setText(
            "번역 화면 숨기기" if visible else "번역 화면 표시"
        )
        self.overlay_edit_button.setText(
            "카드 번역창 조절 끝내기"
            if self._overlay_mode is OverlayMode.EDITING
            else "카드 번역창 위치·크기 조절"
        )

    def set_region_selector_available(
        self,
        available: bool,
        *,
        reason: str = "",
    ) -> None:
        if not isinstance(available, bool):
            raise TypeError("available must be a boolean.")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string.")
        self._region_selector_available = available
        self.region_selector_button.setToolTip("" if available else reason)
        self._update_action_states()

    def set_shortcut_help_available(
        self,
        available: bool,
        *,
        reason: str = "",
    ) -> None:
        if not isinstance(available, bool):
            raise TypeError("available must be a boolean.")
        if not isinstance(reason, str):
            raise TypeError("reason must be a string.")
        self._shortcut_help_available = available
        self.shortcut_help_button.setToolTip("" if available else reason)
        self._update_action_states()

    def set_profile_busy(self, busy: bool, *, message: str = "") -> None:
        self._profile_busy = busy
        self._update_action_states()
        self.profile_editor_dialog.setEnabled(not busy)
        if message:
            self.profile_status_label.setText(message)

    def set_active_profile(self, profile: GameProfile | None) -> None:
        if profile is not None and not isinstance(profile, GameProfile):
            raise TypeError("profile must be GameProfile or None.")
        if self._active_profile != profile:
            self.clear_translation_result()
        self._active_profile = profile
        if profile is None:
            self.profile_status_label.setText(
                "저장된 창 Profile이 없습니다. 전체 Client 테스트를 사용하거나 영역을 설정하세요."
            )
            self.translate_test_button.setText("전체 Client 번역 테스트")
            self.translation_scope_label.setText(
                "임시 전체 Client 번역 테스트 · 저장된 창 영역/Overlay 아님"
            )
            self.auto_translation_status_label.setText(
                "자동 번역: 저장된 창 설정이 필요합니다."
            )
        else:
            default_region = profile.default_region
            additional_count = len(profile.automatic_regions) - 1
            self.profile_status_label.setText(
                f"사용 중: {profile.name} · 기본 영역: {default_region.name} · "
                f"추가 저장 영역 {additional_count}개"
            )
            self.translate_test_button.setText("기본 영역 번역 테스트")
            self.translation_scope_label.setText(
                f"저장 영역 번역 · {default_region.name} · 번역 대상 창 위 화면 사용"
            )
            self.auto_translation_status_label.setText(
                "자동 번역: 감시 준비됨"
                if profile.auto_translation.enabled
                else "자동 번역: 꺼짐 · 창별 번역 영역 설정에서 켤 수 있습니다."
            )
        self._update_action_states()

    def show_auto_translation_status(self, message: str) -> None:
        if not isinstance(message, str) or not message:
            raise ValueError("message must be non-empty text.")
        self.auto_translation_status_label.setText(message)

    def set_saved_profiles(
        self,
        profiles: tuple[GameProfile, ...],
        *,
        active_profile_id: str | None,
        preview_paths: Mapping[str, str] | None = None,
    ) -> None:
        if not isinstance(profiles, tuple) or not all(
            isinstance(profile, GameProfile) for profile in profiles
        ):
            raise TypeError("profiles must be a tuple of GameProfile values.")
        if active_profile_id is not None and not isinstance(active_profile_id, str):
            raise TypeError("active_profile_id must be text or None.")
        if preview_paths is not None and (
            not isinstance(preview_paths, Mapping)
            or not all(
                isinstance(profile_id, str) and isinstance(path, str)
                for profile_id, path in preview_paths.items()
            )
        ):
            raise TypeError("preview_paths must map Profile IDs to paths.")
        selected_item = self.saved_profiles_list.currentItem()
        selected_profile_id = (
            None
            if selected_item is None
            else selected_item.data(Qt.ItemDataRole.UserRole)
        )
        self._saved_profiles = {profile.id: profile for profile in profiles}
        self._profile_preview_paths = {
            profile_id: path
            for profile_id, path in dict(preview_paths or {}).items()
            if profile_id in self._saved_profiles
        }
        previous = self.saved_profiles_list.blockSignals(True)
        self.saved_profiles_list.clear()
        if not profiles:
            self.saved_profiles_label.setText("저장된 창 설정: 없음")
            self.profile_preview_label.setPixmap(QPixmap())
            self.profile_preview_label.setText("저장된 창 설정이 없습니다.")
            self.profile_preview_details_label.clear()
            self._selected_profile_preview = QPixmap()
            self.saved_profiles_list.blockSignals(previous)
            self._update_action_states()
            return
        preferred_profile_id = (
            selected_profile_id
            if selected_profile_id in self._saved_profiles
            else active_profile_id
        )
        preferred_row = 0
        for profile in profiles:
            active_marker = " · 사용 중" if profile.id == active_profile_id else ""
            preview_marker = (
                "예시 화면 보관됨"
                if profile.id in self._profile_preview_paths
                else "예시 화면 없음"
            )
            item = QListWidgetItem(
                f"{profile.name}{active_marker} · {profile.matcher.process_name} · "
                f"제목 {profile.matcher.title_pattern} · "
                f"영역 {len(profile.regions)}개 · {preview_marker}"
            )
            item.setData(Qt.ItemDataRole.UserRole, profile.id)
            item.setToolTip(
                f"Process: {profile.matcher.process_name}\n"
                f"Class: {profile.matcher.window_class}\n"
                f"Title pattern: {profile.matcher.title_pattern}"
            )
            self.saved_profiles_list.addItem(item)
            if profile.id == preferred_profile_id:
                preferred_row = self.saved_profiles_list.count() - 1
        self.saved_profiles_label.setText(
            f"저장된 창 설정 {len(profiles)}개 · 목록에서 선택해 확인하세요."
        )
        self.saved_profiles_list.setCurrentRow(preferred_row)
        self.saved_profiles_list.blockSignals(previous)
        self._show_saved_profile_preview(
            self.saved_profiles_list.item(preferred_row)
        )
        self._update_action_states()

    def _saved_profile_selection_changed(
        self,
        current: QListWidgetItem | None,
        _previous: QListWidgetItem | None,
    ) -> None:
        self._show_saved_profile_preview(current)
        self._update_action_states()

    def _request_selected_profile_delete(self) -> None:
        callback = self._delete_saved_profile_callback
        item = self.saved_profiles_list.currentItem()
        if callback is None or item is None or self._profile_busy:
            return
        profile_id = item.data(Qt.ItemDataRole.UserRole)
        profile = self._saved_profiles.get(profile_id)
        if profile is None:
            return
        answer = QMessageBox.question(
            self,
            "저장된 창 설정 삭제",
            f"'{profile.name}' 설정과 번역 영역, 예시 화면을 삭제할까요?\n"
            "삭제한 설정은 복구할 수 없습니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            callback(profile.id)

    def _show_saved_profile_preview(self, item: QListWidgetItem | None) -> None:
        if item is None:
            self.profile_preview_label.setPixmap(QPixmap())
            self.profile_preview_label.setText("목록에서 설정을 선택하세요.")
            self.profile_preview_details_label.clear()
            self._selected_profile_preview = QPixmap()
            return
        profile_id = item.data(Qt.ItemDataRole.UserRole)
        profile = self._saved_profiles.get(profile_id)
        if profile is None:
            return
        path = self._profile_preview_paths.get(profile.id)
        pixmap = self._load_profile_preview(path)
        if path and pixmap.isNull():
            self._profile_preview_paths.pop(profile.id, None)
            item.setText(
                item.text().replace("예시 화면 보관됨", "예시 화면 없음")
            )
        self._selected_profile_preview = pixmap
        if pixmap.isNull():
            self.profile_preview_label.setPixmap(QPixmap())
            self.profile_preview_label.setText(
                "보관된 예시 화면이 없습니다.\n"
                "이 창을 연결해 영역 설정을 다시 저장하면 생성됩니다."
            )
        else:
            self.profile_preview_label.setText("")
            self._scale_selected_profile_preview()
        self.profile_preview_details_label.setText(
            f"{profile.name} · {profile.matcher.process_name} · "
            f"{profile.matcher.window_class} · 저장 영역 {len(profile.regions)}개"
        )

    @staticmethod
    def _load_profile_preview(path: str | None) -> QPixmap:
        if not path:
            return QPixmap()
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if (
            not reader.canRead()
            or bytes(reader.format()).lower() != b"png"
            or not size.isValid()
            or size.width() > _PROFILE_PREVIEW_MAX_SIZE[0]
            or size.height() > _PROFILE_PREVIEW_MAX_SIZE[1]
        ):
            return QPixmap()
        image = reader.read()
        return QPixmap.fromImage(image) if not image.isNull() else QPixmap()

    def _scale_selected_profile_preview(self) -> None:
        if self._selected_profile_preview.isNull():
            return
        size = self.profile_preview_label.contentsRect().size()
        if size.isEmpty():
            return
        self.profile_preview_label.setPixmap(
            self._selected_profile_preview.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def show_profile_editor(
        self,
        profile: GameProfile,
        frame: CapturedFrame,
        *,
        persisted: bool,
    ) -> None:
        self.profile_editor_dialog.load_profile(
            profile,
            frame,
            persisted=persisted,
        )
        self.profile_editor_dialog.show()
        self.profile_editor_dialog.raise_()
        self.profile_editor_dialog.activateWindow()

    def show_profile_error(self, message: str) -> None:
        self._profile_busy = False
        self._update_action_states()
        self.profile_status_label.setText(message)
        if self.profile_editor_dialog.isVisible():
            self.profile_editor_dialog.show_error(message)

    def show_profile_status(self, message: str) -> None:
        self._profile_busy = False
        self._update_action_states()
        self.profile_status_label.setText(message)

    def show_overlay_status(self, message: str) -> None:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be non-empty text.")
        self.overlay_status_label.setText(message)

    def show_selector_status(self, message: str) -> None:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("message must be non-empty text.")
        self.selector_status_label.setText(message)

    def show_translation_cancelling(self) -> None:
        self.translation_status_label.setText("번역을 취소하고 있습니다…")

    def clear_translation_stream_preview(self) -> None:
        if self._confirmed_translation is not None:
            self._restore_confirmed_translation()
            return
        self.source_preview_label.setText("표시할 영어 문장이 없습니다.")
        self.translation_preview_label.setText("확정된 번역 결과가 없습니다.")
        self.translation_timing_label.clear()

    def show_translation_stream_preview(
        self,
        *,
        source_text: str,
        partial_translation: str,
        first_delta_ms: float,
    ) -> None:
        self.source_preview_label.setText(source_text)
        self.translation_preview_label.setText(f"[임시 번역]\n{partial_translation}")
        self.translation_timing_label.clear()
        self.translation_status_label.setText(
            f"임시 번역 · 첫 응답 {first_delta_ms:.0f}ms · "
            "최종 결과를 확인하고 있습니다…"
        )

    def show_translation_result(
        self,
        *,
        source_text: str,
        translation: str,
        confidence_text: str,
        timing_text: str,
    ) -> None:
        self.source_preview_label.setText(source_text)
        self.translation_preview_label.setText(translation)
        self.translation_timing_label.setText(timing_text)
        status = "번역 완료"
        if confidence_text:
            status = f"{status} · {confidence_text}"
        self._confirmed_translation = (
            source_text,
            translation,
            timing_text,
        )
        self.translation_status_label.setText(status)

    def show_translation_error(self, message: str) -> None:
        if self._confirmed_translation is None:
            self.source_preview_label.setText("표시할 영어 문장이 없습니다.")
            self.translation_preview_label.setText("표시할 번역 결과가 없습니다.")
            self.translation_timing_label.clear()
            self.translation_status_label.setText(message)
            return
        self._restore_confirmed_translation()
        self.translation_status_label.setText(
            f"{message} · 이전 확정 번역을 유지합니다."
        )

    def clear_translation_result(self) -> None:
        self._confirmed_translation = None
        self.source_preview_label.setText("아직 읽은 문장이 없습니다.")
        self.translation_preview_label.setText("아직 번역 결과가 없습니다.")
        self.translation_timing_label.clear()
        self.translation_status_label.setText("새 번역 결과를 기다리고 있습니다.")

    def _restore_confirmed_translation(self) -> None:
        confirmed = self._confirmed_translation
        if confirmed is None:
            return
        source_text, translation, timing_text = confirmed
        self.source_preview_label.setText(source_text)
        self.translation_preview_label.setText(translation)
        self.translation_timing_label.setText(timing_text)

    def selected_game_window(self) -> GameWindow | None:
        selected = self.window_selector.currentData()
        return selected if isinstance(selected, GameWindow) else None

    def show_game_windows(self, windows: tuple[GameWindow, ...]) -> None:
        if self._connected_window is not None:
            self.clear_translation_result()
        self._connected_window = None
        self._update_action_states()
        active = tuple(window for window in windows if not window.minimized)
        self._set_window_candidates(windows)
        if not windows:
            self.status_label.setText("표시 가능한 번역 대상 창을 찾지 못했습니다.")
        elif not active:
            self.status_label.setText(
                f"창 {len(windows)}개를 찾았지만 모두 최소화되어 있습니다. "
                "창을 선택한 뒤 복원해 주세요."
            )
        else:
            self.status_label.setText(
                f"연결 가능한 창 {len(windows)}개를 찾았습니다. 연결할 창을 선택하세요."
            )

    def show_connected_game(self, window: GameWindow, *, reconnected: bool = False) -> None:
        previous = self._connected_window
        if previous is not None and (
            previous.window_id,
            previous.process_id,
        ) != (
            window.window_id,
            window.process_id,
        ):
            self.clear_translation_result()
        self._connected_window = window
        self._set_window_candidates(())
        self._update_action_states()
        state = "자동 재연결됨" if reconnected else "연결됨"
        minimized = " · 최소화됨" if window.minimized else ""
        self.status_label.setText(
            f"{state} · {window.process_name} · {window.title} · "
            f"Client {window.client_width}x{window.client_height} "
            f"@ ({window.client_x}, {window.client_y}) · DPI {window.dpi}{minimized}"
        )

    def show_game_disconnected(self) -> None:
        self.clear_translation_result()
        self._connected_window = None
        self._set_window_candidates(())
        self._update_action_states()
        self.status_label.setText(
            "번역 대상 창 연결이 끊겼습니다. 자동 재연결을 기다리고 있습니다."
        )

    def show_game_window_error(self, message: str) -> None:
        self.clear_translation_result()
        self._connected_window = None
        self._set_window_candidates(())
        self._update_action_states()
        self.status_label.setText(message)

    def show_game_selection_error(self, message: str) -> None:
        self.status_label.setText(message)

    def show_capture_preview(
        self,
        frame: CapturedFrame,
        *,
        capture_ms: float,
        crop_ms: float,
        black_frame: bool,
    ) -> None:
        if frame.pixel_format is not PixelFormat.BGRA8:
            raise ValueError("미리보기는 BGRA8 프레임만 지원합니다.")
        borrowed_image = QImage(
            frame.data,
            frame.width,
            frame.height,
            frame.stride,
            QImage.Format.Format_ARGB32,
        )
        owned_image = borrowed_image.copy().convertToFormat(QImage.Format.Format_RGB32)
        pixmap = QPixmap.fromImage(owned_image)
        preview_size = self.capture_preview_label.contentsRect().size()
        if not preview_size.isEmpty():
            pixmap = pixmap.scaled(
                preview_size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        self.capture_preview_label.setPixmap(pixmap)
        black_status = " · 검은 프레임 감지" if black_frame else ""
        self.capture_status_label.setText(
            f"캡처 완료 · {frame.width}x{frame.height} · "
            f"캡처 {capture_ms:.1f}ms · 영역 처리 {crop_ms:.1f}ms{black_status}"
        )

    def show_capture_error(self, message: str) -> None:
        self.capture_status_label.setText(message)

    def _set_window_candidates(self, windows: tuple[GameWindow, ...]) -> None:
        self.window_selector.clear()
        for window in windows:
            minimized = " · 최소화됨" if window.minimized else ""
            self.window_selector.addItem(
                f"{window.process_name} · {window.title} · "
                f"{window.client_width}x{window.client_height} · DPI {window.dpi}{minimized}",
                window,
            )
        visible = bool(windows)
        self.window_selector.setVisible(visible)
        self.connect_game_button.setVisible(visible)
        self._update_action_states()

    def _update_action_states(self) -> None:
        background_busy = (
            self._window_scan_busy
            or self._capture_busy
            or self._ai_probe_busy
            or self._translation_busy
            or self._profile_busy
        )
        self.find_game_button.setEnabled(
            self._window_detection_available and not background_busy
        )
        self.connect_game_button.setEnabled(
            self.connect_game_button.isVisible() and not background_busy
        )
        can_capture = (
            self._capture_available
            and self._connected_window is not None
            and not self._connected_window.minimized
        )
        self.capture_test_button.setEnabled(can_capture and not background_busy)
        self.profile_editor_button.setEnabled(can_capture and not background_busy)
        self.delete_saved_profile_button.setEnabled(
            self._delete_saved_profile_callback is not None
            and self.saved_profiles_list.currentItem() is not None
            and not background_busy
        )
        self.translate_test_button.setEnabled(
            can_capture and self._translation_available and not background_busy
        )
        self.cancel_translation_button.setEnabled(self._translation_busy)
        self.cancel_translation_button.setToolTip(
            "" if self._translation_busy else "진행 중인 번역이 있을 때 사용할 수 있습니다."
        )
        can_use_overlay = (
            self._overlay_available
            and self._active_profile is not None
            and self._connected_window is not None
            and not self._connected_window.minimized
            and not self._window_scan_busy
            and not self._profile_busy
        )
        self.overlay_toggle_button.setEnabled(can_use_overlay)
        self.inplace_translation_toggle.setEnabled(
            self._inplace_translation_available
            and can_capture
            and self._translation_available
            and self._active_profile is not None
            and self._active_profile.auto_translation.enabled
            and not background_busy
        )
        if not self._inplace_translation_available:
            inplace_tooltip = "Windows 원문 교체 화면을 시작하지 못했습니다."
        elif self._active_profile is None:
            inplace_tooltip = "저장된 창 Profile을 먼저 연결해 주세요."
        elif not self._active_profile.auto_translation.enabled:
            inplace_tooltip = "창별 번역 영역 설정에서 자동 번역을 먼저 켜 주세요."
        elif self._connected_window is None or self._connected_window.minimized:
            inplace_tooltip = "번역 대상 창을 연결하고 최소화를 해제해 주세요."
        elif not self._translation_available:
            inplace_tooltip = self._translation_unavailable_reason
        else:
            inplace_tooltip = (
                "자동 번역의 OCR 대사만 원래 대사칸 위에 표시합니다. "
                "복원에 실패하면 기존 카드 화면을 사용합니다."
            )
        self.inplace_translation_toggle.setToolTip(
            f"{inplace_tooltip} {_INPLACE_POSITION_TOOLTIP}"
        )
        self.overlay_edit_button.setEnabled(can_use_overlay)
        can_open_selector = (
            self._region_selector_available
            and self._active_profile is not None
            and self._connected_window is not None
            and not self._connected_window.minimized
            and not self._window_scan_busy
            and not self._profile_busy
        )
        self.region_selector_button.setEnabled(can_open_selector)
        self.shortcut_help_button.setEnabled(self._shortcut_help_available)
        self.hotkey_settings_button.setEnabled(not background_busy)
        self.settings_button.setEnabled(not background_busy)
        self.profile_translation_settings_button.setEnabled(
            self._active_profile is not None and not background_busy
        )

    def configure_close_policy(
        self,
        *,
        tray_available: bool,
        on_close: Callable[[], None] | None = None,
    ) -> None:
        self._tray_available = tray_available
        self._on_close = on_close

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._scale_selected_profile_preview()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._minimize_to_tray and self._tray_available:
            event.ignore()
            self.hide()
            return
        if self._on_close is not None:
            self._on_close()
        super().closeEvent(event)
