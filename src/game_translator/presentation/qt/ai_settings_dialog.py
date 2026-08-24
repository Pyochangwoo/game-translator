from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
    AiProviderMode,
    AiSettings,
)


class AiSettingsDialog(QDialog):
    """Edit non-secret settings for bundled or externally managed AI."""

    save_requested = Signal()
    test_requested = Signal()
    cancel_test_requested = Signal()

    def __init__(
        self,
        settings: AiSettings,
        parent: QWidget | None = None,
        *,
        bundled_local_available: bool = False,
    ) -> None:
        if not isinstance(settings, AiSettings):
            raise TypeError("settings must be AiSettings.")
        if not isinstance(bundled_local_available, bool):
            raise TypeError("bundled_local_available must be a boolean.")
        super().__init__(parent)
        self._bundled_local_available = bundled_local_available
        self.setWindowTitle("AI 서버 설정")
        self.setModal(False)
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        description = QLabel(
            "Full Local 구성에서는 검증된 내장 Rosetta 서버를 앱이 관리합니다. "
            "WSL/외부 서버를 선택하면 앱은 그 프로세스를 시작하거나 종료하지 않습니다.",
            self,
        )
        description.setWordWrap(True)
        layout.addWidget(description)

        form = QFormLayout()
        self.provider_mode_combo = QComboBox(self)
        self.provider_mode_combo.setObjectName("aiProviderMode")
        self.provider_mode_combo.addItem("사용 안 함", AiProviderMode.DISABLED)
        self.provider_mode_combo.addItem(
            "내장 로컬 Rosetta (Full Local)",
            AiProviderMode.LOCAL_BUNDLED,
        )
        self.provider_mode_combo.addItem(
            "WSL / 외부 OpenAI 호환 서버",
            AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        )
        provider_model = self.provider_mode_combo.model()
        local_index = self.provider_mode_combo.findData(AiProviderMode.LOCAL_BUNDLED)
        if isinstance(provider_model, QStandardItemModel):
            provider_model.item(local_index).setEnabled(bundled_local_available)
        form.addRow("연결 방식", self.provider_mode_combo)

        self.url_edit = QLineEdit(self)
        self.url_edit.setObjectName("aiChatCompletionsUrl")
        self.url_edit.setPlaceholderText(
            "http://127.0.0.1:8080/v1/chat/completions"
        )
        self.url_edit.setAccessibleName("AI 채팅 완료 주소")
        form.addRow("서버 주소", self.url_edit)

        self.model_edit = QLineEdit(self)
        self.model_edit.setObjectName("aiModel")
        self.model_edit.setPlaceholderText("서버에 로드된 모델 이름")
        self.model_edit.setAccessibleName("AI 모델 이름")
        form.addRow("모델", self.model_edit)

        self.timeout_spin = QDoubleSpinBox(self)
        self.timeout_spin.setObjectName("aiTimeoutSeconds")
        self.timeout_spin.setRange(0.1, 600.0)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setSingleStep(1.0)
        self.timeout_spin.setSuffix("초")
        form.addRow("응답 제한 시간", self.timeout_spin)
        layout.addLayout(form)

        self.status_label = QLabel("설정을 확인한 뒤 연결 테스트를 실행할 수 있습니다.", self)
        self.status_label.setObjectName("aiConnectionStatus")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        actions = QHBoxLayout()
        self.save_button = QPushButton("저장", self)
        self.save_button.setObjectName("saveAiSettings")
        self.test_button = QPushButton("연결 테스트", self)
        self.test_button.setObjectName("testAiConnection")
        self.cancel_test_button = QPushButton("테스트 취소", self)
        self.cancel_test_button.setObjectName("cancelAiConnectionTest")
        self.cancel_test_button.setEnabled(False)
        self.close_button = QPushButton("닫기", self)
        actions.addWidget(self.save_button)
        actions.addWidget(self.test_button)
        actions.addWidget(self.cancel_test_button)
        actions.addStretch(1)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)

        self.provider_mode_combo.currentIndexChanged.connect(
            self._update_provider_fields
        )
        self.save_button.clicked.connect(
            lambda _checked=False: self.save_requested.emit()
        )
        self.test_button.clicked.connect(
            lambda _checked=False: self.test_requested.emit()
        )
        self.cancel_test_button.clicked.connect(
            lambda _checked=False: self.cancel_test_requested.emit()
        )
        self.close_button.clicked.connect(self.close)
        self.load_settings(settings)

    def load_settings(self, settings: AiSettings) -> None:
        if not isinstance(settings, AiSettings):
            raise TypeError("settings must be AiSettings.")
        index = self.provider_mode_combo.findData(settings.provider_mode)
        if index < 0:
            raise ValueError("unsupported AI provider mode.")
        self.provider_mode_combo.setCurrentIndex(index)
        self.url_edit.setText(settings.chat_completions_url)
        self.model_edit.setText(settings.model)
        self.timeout_spin.setValue(settings.timeout_seconds)
        self._update_provider_fields()

    def settings_value(self) -> AiSettings:
        try:
            provider_mode = AiProviderMode(self.provider_mode_combo.currentData())
        except (TypeError, ValueError):
            raise ValueError("AI provider mode is invalid.") from None
        if (
            provider_mode is AiProviderMode.LOCAL_BUNDLED
            and not self._bundled_local_available
        ):
            raise ValueError("Bundled local AI is unavailable in this installation.")
        return AiSettings(
            provider_mode=provider_mode,
            chat_completions_url=self.url_edit.text(),
            model=self.model_edit.text(),
            timeout_seconds=self.timeout_spin.value(),
        )

    def set_probe_busy(self, busy: bool) -> None:
        self.provider_mode_combo.setEnabled(not busy)
        self.save_button.setEnabled(not busy)
        self.cancel_test_button.setEnabled(busy)
        self.close_button.setEnabled(not busy)
        if busy:
            self.url_edit.setEnabled(False)
            self.model_edit.setEnabled(False)
            self.timeout_spin.setEnabled(False)
            self.test_button.setEnabled(False)
            self.status_label.setText(
                "AI 서버에 연결하고 샘플 문장의 스트림 번역을 확인하고 있습니다…"
            )
            return
        self._update_provider_fields()

    def show_saved(self) -> None:
        self.status_label.setText("AI 서버 설정을 저장했습니다.")

    def show_invalid_settings(self) -> None:
        self.status_label.setText(
            "연결 방식, 서버 주소와 모델 이름을 확인해 주세요. "
            "내장 로컬 모드는 Full Local 구성 요소가 설치되어 있어야 합니다."
        )

    def show_save_error(self) -> None:
        self.status_label.setText(
            "설정을 저장하지 못했습니다. 잠시 후 다시 시도해 주세요."
        )

    def show_other_task_busy(self) -> None:
        self.status_label.setText(
            "번역 대상 창 검색이나 캡처가 끝난 뒤 연결 테스트를 다시 실행해 주세요."
        )

    def show_cancelling(self) -> None:
        self.cancel_test_button.setEnabled(False)
        self.status_label.setText("연결 테스트를 취소하고 있습니다…")

    def show_cancelled(self) -> None:
        self.set_probe_busy(False)
        self.status_label.setText("연결 테스트를 취소했습니다.")

    def show_transport_error(self) -> None:
        self.set_probe_busy(False)
        self.status_label.setText(
            "AI 서버에 연결하지 못했습니다. "
            "내장 구성 요소 또는 외부 서버 주소를 확인해 주세요."
        )

    def show_plain_validation_error(self) -> None:
        self.set_probe_busy(False)
        self.status_label.setText(
            "AI 서버에는 연결했지만 한국어 번역 응답을 확인하지 못했습니다. "
            "서버에 Rosetta 번역 모델이 로드되어 있는지 확인해 주세요."
        )

    def show_unexpected_error(self) -> None:
        self.set_probe_busy(False)
        self.status_label.setText(
            "연결 테스트를 완료하지 못했습니다. 잠시 후 다시 시도해 주세요."
        )

    def show_success(
        self,
        *,
        first_delta_ms: float,
        stream_ms: float,
        validation_ms: float,
    ) -> None:
        self.set_probe_busy(False)
        self.status_label.setText(
            "연결 성공 · "
            f"첫 응답 {first_delta_ms:.0f}ms · "
            f"전체 응답 {stream_ms:.0f}ms · "
            f"번역 내용 검사 {validation_ms:.1f}ms"
        )

    def _update_provider_fields(self) -> None:
        try:
            provider_mode = AiProviderMode(self.provider_mode_combo.currentData())
        except (TypeError, ValueError):
            provider_mode = AiProviderMode.DISABLED
        enabled = provider_mode is not AiProviderMode.DISABLED
        external = provider_mode is AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL
        local_unavailable = (
            provider_mode is AiProviderMode.LOCAL_BUNDLED
            and not self._bundled_local_available
        )
        if provider_mode is AiProviderMode.LOCAL_BUNDLED:
            self.url_edit.setText(BUNDLED_LOCAL_CHAT_COMPLETIONS_URL)
            self.model_edit.setText(BUNDLED_LOCAL_MODEL_ALIAS)
        self.url_edit.setEnabled(external)
        self.model_edit.setEnabled(external)
        self.timeout_spin.setEnabled(enabled and not local_unavailable)
        self.test_button.setEnabled(enabled and not local_unavailable)
        if local_unavailable:
            self.status_label.setText(
                "현재 설치는 BASE 구성입니다. 내장 로컬 Rosetta는 FULL_LOCAL에서만 "
                "사용할 수 있습니다."
            )


__all__ = ["AiSettingsDialog"]
