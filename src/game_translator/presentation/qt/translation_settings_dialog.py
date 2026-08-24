from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from game_translator.application.structured_enrichment import build_prompt_preview
from game_translator.application.translation_settings_facade import (
    SecretUpdate,
    SecretUpdateKind,
    TranslationSettingsView,
)
from game_translator.domain.context import ContextSettings
from game_translator.domain.glossary import GlossaryEntryType
from game_translator.domain.translation_settings import (
    AiProviderKind,
    AiProviderProfile,
    GlossaryDistributionScope,
    GlossaryRecordEntry,
    GlossaryReviewStatus,
    PromptProfile,
    TokenLimitField,
    new_glossary_record_entry,
)
from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)


class TranslationSettingsDialog(QDialog):
    save_requested = Signal()
    context_save_requested = Signal()
    glossary_save_requested = Signal()
    glossary_delete_requested = Signal(str)
    glossary_import_requested = Signal(str)
    glossary_export_requested = Signal(str)
    ai_test_requested = Signal(str)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        bundled_local_available: bool = False,
    ) -> None:
        if not isinstance(bundled_local_available, bool):
            raise TypeError("bundled_local_available must be a boolean.")
        super().__init__(parent)
        self._bundled_local_available = bundled_local_available
        self.setWindowTitle("Profile별 AI · Prompt · 용어집")
        self.setModal(False)
        self.resize(880, 720)
        self._view: TranslationSettingsView | None = None
        self._selected_glossary_entry_id: str | None = None

        layout = QVBoxLayout(self)
        self.profile_label = QLabel("현재 창 Profile을 선택해 주세요.", self)
        self.profile_label.setObjectName("translationSettingsProfile")
        self.profile_label.setWordWrap(True)
        layout.addWidget(self.profile_label)

        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("translationSettingsTabs")
        layout.addWidget(self.tabs, 1)
        self._build_ai_tab()
        self._build_prompt_tab()
        self._build_context_tab()
        self._build_glossary_tab()

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("translationSettingsStatus")
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        actions = QHBoxLayout()
        self.save_button = QPushButton("AI · Prompt 저장", self)
        self.save_button.setObjectName("saveTranslationSettings")
        self.close_button = QPushButton("닫기", self)
        actions.addWidget(self.save_button)
        actions.addStretch(1)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        self.save_button.clicked.connect(lambda _checked=False: self.save_requested.emit())
        self.close_button.clicked.connect(self.close)
        self.set_busy(False)

    @property
    def profile_id(self) -> str | None:
        return None if self._view is None else self._view.settings.profile_id

    def _build_ai_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "빠른 번역과 학습 상세 요청의 endpoint·모델·생성 옵션을 따로 설정합니다. "
            "API key는 Windows Credential Manager에만 저장됩니다.",
            tab,
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.fast_ai_widgets = self._add_ai_form(layout, tab, "빠른 번역", "fast")
        self.detail_ai_widgets = self._add_ai_form(layout, tab, "학습 상세", "detail")
        layout.addStretch(1)
        self.tabs.addTab(tab, "AI")

    def _add_ai_form(
        self,
        parent_layout: QVBoxLayout,
        parent: QWidget,
        title: str,
        prefix: str,
    ) -> dict[str, QWidget]:
        heading = QLabel(title, parent)
        heading.setStyleSheet("font-weight: 700; margin-top: 8px;")
        parent_layout.addWidget(heading)
        form = QFormLayout()
        enabled = QCheckBox("사용", parent)
        enabled.setObjectName(f"{prefix}AiEnabled")
        provider = QComboBox(parent)
        provider.setObjectName(f"{prefix}AiProvider")
        provider.addItem("OpenAI 호환 외부", AiProviderKind.OPENAI_COMPATIBLE)
        provider.addItem("내장 로컬 Rosetta", AiProviderKind.LOCAL_BUNDLED)
        provider.setProperty("credentialAvailable", False)
        provider.setProperty("bundledLocalAvailable", self._bundled_local_available)
        provider_model = provider.model()
        local_index = provider.findData(AiProviderKind.LOCAL_BUNDLED)
        if isinstance(provider_model, QStandardItemModel):
            provider_model.item(local_index).setEnabled(
                self._bundled_local_available
            )
        url = QLineEdit(parent)
        url.setObjectName(f"{prefix}AiUrl")
        model = QLineEdit(parent)
        model.setObjectName(f"{prefix}AiModel")
        timeout = QDoubleSpinBox(parent)
        timeout.setRange(0.1, 600.0)
        timeout.setDecimals(1)
        timeout.setSuffix("초")
        temperature = QDoubleSpinBox(parent)
        temperature.setRange(0, 2)
        temperature.setDecimals(2)
        temperature.setSingleStep(0.1)
        tokens = QSpinBox(parent)
        tokens.setRange(1, 8192)
        token_field = QComboBox(parent)
        token_field.addItem("max_completion_tokens", TokenLimitField.MAX_COMPLETION_TOKENS)
        token_field.addItem("max_tokens (구형 호환)", TokenLimitField.MAX_TOKENS)
        secret = QLineEdit(parent)
        secret.setEchoMode(QLineEdit.EchoMode.Password)
        secret.setPlaceholderText("비워 두면 기존 key 유지")
        secret.setObjectName(f"{prefix}AiApiKey")
        clear_secret = QCheckBox("저장된 API key 삭제", parent)
        secret_status = QLabel("", parent)
        secret_status.setTextFormat(Qt.TextFormat.PlainText)
        test_button = QPushButton(f"{title} 연결 테스트", parent)
        test_button.setObjectName(f"{prefix}AiConnectionTest")
        form.addRow("활성화", enabled)
        form.addRow("Provider", provider)
        form.addRow("Chat Completions URL", url)
        form.addRow("모델", model)
        form.addRow("제한 시간", timeout)
        form.addRow("temperature", temperature)
        form.addRow("최대 생성 token", tokens)
        form.addRow("token 필드", token_field)
        form.addRow("API key", secret)
        form.addRow("", clear_secret)
        form.addRow("Credential 상태", secret_status)
        form.addRow("", test_button)
        parent_layout.addLayout(form)
        secret.textEdited.connect(lambda _text, clear=clear_secret: clear.setChecked(False))
        clear_secret.toggled.connect(
            lambda checked, edit=secret: edit.clear() if checked else None
        )
        test_button.clicked.connect(
            lambda _checked=False, stage=prefix: self.ai_test_requested.emit(stage)
        )
        widgets = {
            "enabled": enabled,
            "provider": provider,
            "url": url,
            "model": model,
            "timeout": timeout,
            "temperature": temperature,
            "tokens": tokens,
            "token_field": token_field,
            "secret": secret,
            "clear_secret": clear_secret,
            "secret_status": secret_status,
            "test": test_button,
        }
        provider.currentIndexChanged.connect(
            lambda _index, current=widgets: self._sync_ai_provider(current)
        )
        return widgets

    def _build_prompt_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "사용자 Prompt는 앱의 고정 안전 지시를 대체하지 않고 뒤에 추가됩니다. "
            "저장 즉시 새 번역과 cache key에 반영됩니다.",
            tab,
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addWidget(QLabel("Stage 1 추가 지시", tab))
        self.stage1_prompt_edit = QPlainTextEdit(tab)
        self.stage1_prompt_edit.setObjectName("stage1CustomPrompt")
        self.stage1_prompt_edit.setPlaceholderText(
            "예: 초급 학습자에게 유용한 표현을 우선해 주세요."
        )
        layout.addWidget(self.stage1_prompt_edit)
        layout.addWidget(QLabel("Stage 2 추가 지시", tab))
        self.stage2_prompt_edit = QPlainTextEdit(tab)
        self.stage2_prompt_edit.setObjectName("stage2CustomPrompt")
        layout.addWidget(self.stage2_prompt_edit)
        layout.addWidget(QLabel("SYSTEM Prompt 미리보기 (원문·ID·비밀 제외)", tab))
        self.prompt_preview = QPlainTextEdit(tab)
        self.prompt_preview.setObjectName("promptPreview")
        self.prompt_preview.setReadOnly(True)
        layout.addWidget(self.prompt_preview, 1)
        self.stage1_prompt_edit.textChanged.connect(self._refresh_prompt_preview)
        self.stage2_prompt_edit.textChanged.connect(self._refresh_prompt_preview)
        self.tabs.addTab(tab, "Prompt")

    def _build_context_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "한 문장씩 번역하더라도 직전 대사를 메모리에서만 선택해 새 요청의 문맥으로 "
            "전달합니다. Profile 전환과 수동 초기화 시 대사 기록은 삭제됩니다.",
            tab,
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.context_enabled_checkbox = QCheckBox("직전 대사 문맥 사용", tab)
        self.context_previous_count_spin = QSpinBox(tab)
        self.context_previous_count_spin.setRange(0, 10)
        self.context_token_budget_spin = QSpinBox(tab)
        self.context_token_budget_spin.setRange(1, 1_200)
        self.context_token_budget_spin.setSuffix(" token")
        self.context_include_translation_checkbox = QCheckBox(
            "이전 한국어 번역도 함께 전달",
            tab,
        )
        self.context_inactivity_spin = QSpinBox(tab)
        self.context_inactivity_spin.setRange(0, 1_440)
        self.context_inactivity_spin.setSuffix("분")
        self.context_inactivity_spin.setSpecialValueText("사용 안 함")
        form.addRow("활성화", self.context_enabled_checkbox)
        form.addRow("이전 문장 수", self.context_previous_count_spin)
        form.addRow("문맥 token 예산", self.context_token_budget_spin)
        form.addRow("번역 포함", self.context_include_translation_checkbox)
        form.addRow("비활성 자동 초기화", self.context_inactivity_spin)
        layout.addLayout(form)
        self.save_context_button = QPushButton("문맥 설정 저장", tab)
        self.save_context_button.setObjectName("saveContextSettings")
        self.save_context_button.clicked.connect(
            lambda _checked=False: self.context_save_requested.emit()
        )
        layout.addWidget(self.save_context_button)
        layout.addStretch(1)
        self.tabs.addTab(tab, "문맥")

    def _build_glossary_tab(self) -> None:
        tab = QWidget(self.tabs)
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "현재 문장에서 정확히 일치한 승인·활성 항목만 번역 SYSTEM에 전달됩니다. "
            "가져온 항목은 검토 승인 전까지 비활성 상태입니다.",
            tab,
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.glossary_table = QTableWidget(0, 6, tab)
        self.glossary_table.setObjectName("glossaryEntries")
        self.glossary_table.setHorizontalHeaderLabels(
            ("원문", "번역", "종류", "우선순위", "활성", "검토")
        )
        self.glossary_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.glossary_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.glossary_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch
        )
        self.glossary_table.itemSelectionChanged.connect(
            self._load_selected_glossary_entry
        )
        layout.addWidget(self.glossary_table, 1)
        form = QFormLayout()
        self.glossary_source_edit = QLineEdit(tab)
        self.glossary_target_edit = QLineEdit(tab)
        self.glossary_type_combo = QComboBox(tab)
        for entry_type in GlossaryEntryType:
            self.glossary_type_combo.addItem(entry_type.value, entry_type)
        self.glossary_priority_spin = QSpinBox(tab)
        self.glossary_priority_spin.setRange(-1_000_000, 1_000_000)
        self.glossary_case_checkbox = QCheckBox("대소문자 구분", tab)
        self.glossary_enabled_checkbox = QCheckBox("번역에 사용", tab)
        self.glossary_approved_checkbox = QCheckBox("검토 승인", tab)
        self.glossary_notes_edit = QLineEdit(tab)
        form.addRow("영어 원문", self.glossary_source_edit)
        form.addRow("고정 번역", self.glossary_target_edit)
        form.addRow("종류", self.glossary_type_combo)
        form.addRow("우선순위", self.glossary_priority_spin)
        form.addRow("일치 정책", self.glossary_case_checkbox)
        form.addRow("상태", self.glossary_enabled_checkbox)
        form.addRow("검토", self.glossary_approved_checkbox)
        form.addRow("메모 (모델에 전송 안 함)", self.glossary_notes_edit)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.new_glossary_button = QPushButton("새 항목", tab)
        self.save_glossary_button = QPushButton("항목 저장", tab)
        self.delete_glossary_button = QPushButton("선택 삭제", tab)
        self.import_glossary_button = QPushButton("CSV 가져오기", tab)
        self.export_glossary_button = QPushButton("CSV 내보내기", tab)
        for button in (
            self.new_glossary_button,
            self.save_glossary_button,
            self.delete_glossary_button,
            self.import_glossary_button,
            self.export_glossary_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.new_glossary_button.clicked.connect(
            lambda _checked=False: self._clear_glossary_editor()
        )
        self.save_glossary_button.clicked.connect(
            lambda _checked=False: self.glossary_save_requested.emit()
        )
        self.delete_glossary_button.clicked.connect(self._request_glossary_delete)
        self.import_glossary_button.clicked.connect(self._choose_glossary_import)
        self.export_glossary_button.clicked.connect(self._choose_glossary_export)
        self.tabs.addTab(tab, "용어집")

    def load_view(self, view: TranslationSettingsView, profile_name: str) -> None:
        if not isinstance(view, TranslationSettingsView):
            raise TypeError("view must be TranslationSettingsView.")
        self._view = view
        self.profile_label.setText(f"활성 Profile: {profile_name}")
        self._load_ai(self.fast_ai_widgets, view.settings.fast_ai)
        self._load_ai(self.detail_ai_widgets, view.settings.detail_ai)
        self._show_secret_status(
            self.fast_ai_widgets,
            view.credential_store_available,
            view.fast_secret_present,
        )
        self._show_secret_status(
            self.detail_ai_widgets,
            view.credential_store_available,
            view.detail_secret_present,
        )
        self.stage1_prompt_edit.setPlainText(
            view.settings.prompt.stage1_custom_prompt
        )
        self.stage2_prompt_edit.setPlainText(
            view.settings.prompt.stage2_custom_prompt
        )
        self._load_context(view.context_settings)
        self._load_glossary_table()
        self._refresh_prompt_preview()
        self.set_busy(False)
        self.status_label.setText(
            f"설정을 불러왔습니다. Prompt v{view.settings.prompt.version}, "
            f"Glossary v{view.settings.glossary.version}"
        )

    def ai_prompt_value(
        self,
    ) -> tuple[
        AiProviderProfile,
        AiProviderProfile,
        PromptProfile,
        SecretUpdate,
        SecretUpdate,
    ]:
        if self._view is None:
            raise ValueError("translation settings are not loaded.")
        settings = self._view.settings
        return (
            self._ai_value(self.fast_ai_widgets, settings.fast_ai),
            self._ai_value(self.detail_ai_widgets, settings.detail_ai),
            replace(
                settings.prompt,
                stage1_custom_prompt=self.stage1_prompt_edit.toPlainText(),
                stage2_custom_prompt=self.stage2_prompt_edit.toPlainText(),
            ),
            self._secret_update(self.fast_ai_widgets),
            self._secret_update(self.detail_ai_widgets),
        )

    def glossary_entry_value(self) -> GlossaryRecordEntry:
        review_status = (
            GlossaryReviewStatus.APPROVED
            if self.glossary_approved_checkbox.isChecked()
            else GlossaryReviewStatus.PENDING
        )
        enabled = self.glossary_enabled_checkbox.isChecked()
        if review_status is GlossaryReviewStatus.PENDING:
            enabled = False
        return new_glossary_record_entry(
            entry_id=self._selected_glossary_entry_id or str(uuid4()),
            source=self.glossary_source_edit.text(),
            target=self.glossary_target_edit.text(),
            entry_type=GlossaryEntryType(self.glossary_type_combo.currentData()),
            case_sensitive=self.glossary_case_checkbox.isChecked(),
            priority=self.glossary_priority_spin.value(),
            enabled=enabled,
            notes=self.glossary_notes_edit.text(),
            review_status=review_status,
            distribution_scope=GlossaryDistributionScope.LOCAL_ONLY,
        )

    def context_value(self) -> ContextSettings:
        if self._view is None:
            raise ValueError("translation settings are not loaded.")
        return ContextSettings(
            enabled=self.context_enabled_checkbox.isChecked(),
            previous_sentence_count=self.context_previous_count_spin.value(),
            token_budget=self.context_token_budget_spin.value(),
            include_previous_translation=(
                self.context_include_translation_checkbox.isChecked()
            ),
            inactivity_reset_minutes=self.context_inactivity_spin.value(),
        )

    def ai_profile_value(self, stage: str) -> AiProviderProfile:
        if self._view is None:
            raise ValueError("translation settings are not loaded.")
        if stage == "fast":
            return self._ai_value(
                self.fast_ai_widgets,
                self._view.settings.fast_ai,
            )
        if stage == "detail":
            return self._ai_value(
                self.detail_ai_widgets,
                self._view.settings.detail_ai,
            )
        raise ValueError("AI test stage must be fast or detail.")

    def ai_test_value(self, stage: str) -> tuple[AiProviderProfile, SecretUpdate]:
        if stage == "fast":
            return self.ai_profile_value(stage), self._secret_update(
                self.fast_ai_widgets
            )
        if stage == "detail":
            return self.ai_profile_value(stage), self._secret_update(
                self.detail_ai_widgets
            )
        raise ValueError("AI test stage must be fast or detail.")

    def set_busy(self, busy: bool) -> None:
        self.tabs.setEnabled(not busy and self._view is not None)
        self.save_button.setEnabled(not busy and self._view is not None)
        if busy:
            self.status_label.setText("설정을 처리하고 있습니다…")

    def show_error(self, message: str) -> None:
        self.set_busy(False)
        self.status_label.setText(message)

    def show_saved(self, view: TranslationSettingsView, profile_name: str) -> None:
        self.load_view(view, profile_name)
        self.status_label.setText("AI · Prompt 설정을 저장하고 새 요청에 반영했습니다.")

    def show_updated(
        self,
        view: TranslationSettingsView,
        profile_name: str,
        message: str,
    ) -> None:
        self.load_view(view, profile_name)
        self.status_label.setText(message)

    def show_message(self, message: str) -> None:
        self.set_busy(False)
        self.status_label.setText(message)

    def _load_ai(
        self,
        widgets: dict[str, QWidget],
        profile: AiProviderProfile,
    ) -> None:
        widgets["enabled"].setChecked(profile.enabled)  # type: ignore[attr-defined]
        provider_index = widgets["provider"].findData(profile.provider)  # type: ignore[attr-defined]
        widgets["provider"].setCurrentIndex(provider_index)  # type: ignore[attr-defined]
        widgets["url"].setText(profile.base_url)  # type: ignore[attr-defined]
        widgets["model"].setText(profile.model)  # type: ignore[attr-defined]
        widgets["timeout"].setValue(profile.timeout_ms / 1_000)  # type: ignore[attr-defined]
        widgets["temperature"].setValue(profile.temperature)  # type: ignore[attr-defined]
        widgets["tokens"].setValue(profile.max_new_tokens)  # type: ignore[attr-defined]
        index = widgets["token_field"].findData(profile.token_limit_field)  # type: ignore[attr-defined]
        widgets["token_field"].setCurrentIndex(index)  # type: ignore[attr-defined]
        widgets["secret"].clear()  # type: ignore[attr-defined]
        widgets["clear_secret"].setChecked(False)  # type: ignore[attr-defined]
        self._sync_ai_provider(widgets)

    def _load_context(self, settings: ContextSettings) -> None:
        self.context_enabled_checkbox.setChecked(settings.enabled)
        self.context_previous_count_spin.setValue(settings.previous_sentence_count)
        self.context_token_budget_spin.setValue(settings.token_budget)
        self.context_include_translation_checkbox.setChecked(
            settings.include_previous_translation
        )
        self.context_inactivity_spin.setValue(settings.inactivity_reset_minutes)

    def _show_secret_status(
        self,
        widgets: dict[str, QWidget],
        available: bool,
        present: bool,
    ) -> None:
        widgets["provider"].setProperty("credentialAvailable", available)
        widgets["provider"].setProperty("secretPresent", present)
        self._sync_ai_provider(widgets)

    @staticmethod
    def _sync_ai_provider(widgets: dict[str, QWidget]) -> None:
        provider = widgets["provider"]  # type: ignore[assignment]
        local = (
            AiProviderKind(provider.currentData())  # type: ignore[attr-defined]
            is AiProviderKind.LOCAL_BUNDLED
        )
        local_available = bool(provider.property("bundledLocalAvailable"))  # type: ignore[attr-defined]
        if local:
            widgets["url"].setText(BUNDLED_LOCAL_CHAT_COMPLETIONS_URL)  # type: ignore[attr-defined]
            widgets["model"].setText(BUNDLED_LOCAL_MODEL_ALIAS)  # type: ignore[attr-defined]
            widgets["secret"].clear()  # type: ignore[attr-defined]
            widgets["clear_secret"].setChecked(False)  # type: ignore[attr-defined]
        widgets["url"].setEnabled(not local)
        widgets["model"].setEnabled(not local)
        credential_available = bool(provider.property("credentialAvailable"))  # type: ignore[attr-defined]
        secret_present = bool(provider.property("secretPresent"))  # type: ignore[attr-defined]
        widgets["secret"].setEnabled(credential_available and not local)
        widgets["clear_secret"].setEnabled(credential_available and not local)
        widgets["test"].setEnabled(not local or local_available)
        if local and not local_available:
            message = "현재 BASE 구성에서는 내장 로컬 Provider를 사용할 수 없음"
        elif local:
            message = "내장 로컬 Provider · API key 불필요"
        elif not credential_available:
            message = "Credential Manager 사용 불가 · 평문 저장 비활성"
        else:
            message = "저장됨" if secret_present else "저장된 key 없음"
        widgets["secret_status"].setText(message)  # type: ignore[attr-defined]

    @staticmethod
    def _ai_value(
        widgets: dict[str, QWidget],
        original: AiProviderProfile,
    ) -> AiProviderProfile:
        provider_kind = AiProviderKind(
            widgets["provider"].currentData()  # type: ignore[attr-defined]
        )
        if (
            provider_kind is AiProviderKind.LOCAL_BUNDLED
            and not bool(
                widgets["provider"].property(  # type: ignore[attr-defined]
                    "bundledLocalAvailable"
                )
            )
        ):
            raise ValueError("Bundled local AI is unavailable in this installation.")
        return replace(
            original,
            enabled=widgets["enabled"].isChecked(),  # type: ignore[attr-defined]
            provider=provider_kind,
            base_url=widgets["url"].text(),  # type: ignore[attr-defined]
            model=widgets["model"].text(),  # type: ignore[attr-defined]
            timeout_ms=round(widgets["timeout"].value() * 1_000),  # type: ignore[attr-defined]
            temperature=widgets["temperature"].value(),  # type: ignore[attr-defined]
            max_new_tokens=widgets["tokens"].value(),  # type: ignore[attr-defined]
            token_limit_field=TokenLimitField(
                widgets["token_field"].currentData()  # type: ignore[attr-defined]
            ),
        )

    @staticmethod
    def _secret_update(widgets: dict[str, QWidget]) -> SecretUpdate:
        if widgets["clear_secret"].isChecked():  # type: ignore[attr-defined]
            return SecretUpdate(SecretUpdateKind.CLEAR)
        secret = widgets["secret"].text()  # type: ignore[attr-defined]
        if secret:
            return SecretUpdate(SecretUpdateKind.REPLACE, secret)
        return SecretUpdate()

    def _refresh_prompt_preview(self) -> None:
        if self._view is None:
            self.prompt_preview.clear()
            return
        try:
            profile = replace(
                self._view.settings.prompt,
                stage1_custom_prompt=self.stage1_prompt_edit.toPlainText(),
                stage2_custom_prompt=self.stage2_prompt_edit.toPlainText(),
            )
            preview = build_prompt_preview(profile)
        except (TypeError, ValueError) as error:
            self.prompt_preview.setPlainText(f"Prompt 입력 오류: {error}")
            return
        self.prompt_preview.setPlainText(
            "[Stage 1 SYSTEM]\n"
            f"{preview.stage1_system}\n\n"
            "[Stage 2 SYSTEM]\n"
            f"{preview.stage2_system}"
        )

    def _load_glossary_table(self) -> None:
        if self._view is None:
            self.glossary_table.setRowCount(0)
            return
        entries = self._view.settings.glossary.entries
        self.glossary_table.setRowCount(len(entries))
        for row, record in enumerate(entries):
            values = (
                record.entry.source,
                record.entry.target,
                record.entry.entry_type.value,
                str(record.entry.priority),
                "예" if record.enabled else "아니오",
                record.review_status.value,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record.entry.entry_id)
                self.glossary_table.setItem(row, column, item)
        self._clear_glossary_editor()

    def _load_selected_glossary_entry(self) -> None:
        if self._view is None:
            return
        row = self.glossary_table.currentRow()
        item = self.glossary_table.item(row, 0) if row >= 0 else None
        entry_id = None if item is None else item.data(Qt.ItemDataRole.UserRole)
        record = next(
            (
                candidate
                for candidate in self._view.settings.glossary.entries
                if candidate.entry.entry_id == entry_id
            ),
            None,
        )
        if record is None:
            return
        self._selected_glossary_entry_id = record.entry.entry_id
        self.glossary_source_edit.setText(record.entry.source)
        self.glossary_target_edit.setText(record.entry.target)
        self.glossary_type_combo.setCurrentIndex(
            self.glossary_type_combo.findData(record.entry.entry_type)
        )
        self.glossary_priority_spin.setValue(record.entry.priority)
        self.glossary_case_checkbox.setChecked(record.entry.case_sensitive)
        self.glossary_enabled_checkbox.setChecked(record.enabled)
        self.glossary_approved_checkbox.setChecked(
            record.review_status is GlossaryReviewStatus.APPROVED
        )
        self.glossary_notes_edit.setText(record.notes)

    def _clear_glossary_editor(self) -> None:
        self._selected_glossary_entry_id = None
        self.glossary_table.clearSelection()
        self.glossary_source_edit.clear()
        self.glossary_target_edit.clear()
        self.glossary_type_combo.setCurrentIndex(0)
        self.glossary_priority_spin.setValue(0)
        self.glossary_case_checkbox.setChecked(False)
        self.glossary_enabled_checkbox.setChecked(True)
        self.glossary_approved_checkbox.setChecked(True)
        self.glossary_notes_edit.clear()

    def _request_glossary_delete(self, _checked: bool = False) -> None:
        if self._selected_glossary_entry_id is not None:
            self.glossary_delete_requested.emit(self._selected_glossary_entry_id)

    def _choose_glossary_import(self, _checked: bool = False) -> None:
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "용어집 CSV 가져오기",
            "",
            "CSV (*.csv)",
        )
        if path:
            self.glossary_import_requested.emit(str(Path(path)))

    def _choose_glossary_export(self, _checked: bool = False) -> None:
        path, _filter = QFileDialog.getSaveFileName(
            self,
            "용어집 CSV 내보내기",
            "glossary.csv",
            "CSV (*.csv)",
        )
        if path:
            self.glossary_export_requested.emit(str(Path(path)))


__all__ = ["TranslationSettingsDialog"]
