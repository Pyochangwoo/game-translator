from __future__ import annotations

import pytest

from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
    AiProviderMode,
    AiSettings,
)
from game_translator.presentation.qt.ai_settings_dialog import AiSettingsDialog


def test_bundled_local_mode_uses_fixed_endpoint_and_keeps_timeout_editable(qtbot) -> None:
    dialog = AiSettingsDialog(AiSettings(), bundled_local_available=True)
    qtbot.addWidget(dialog)

    index = dialog.provider_mode_combo.findData(AiProviderMode.LOCAL_BUNDLED)
    assert index >= 0
    dialog.provider_mode_combo.setCurrentIndex(index)

    assert dialog.url_edit.text() == BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
    assert dialog.model_edit.text() == BUNDLED_LOCAL_MODEL_ALIAS
    assert not dialog.url_edit.isEnabled()
    assert not dialog.model_edit.isEnabled()
    assert dialog.timeout_spin.isEnabled()
    assert dialog.test_button.isEnabled()
    assert dialog.settings_value().provider_mode is AiProviderMode.LOCAL_BUNDLED


def test_base_install_disables_bundled_local_selection(qtbot) -> None:
    dialog = AiSettingsDialog(AiSettings())
    qtbot.addWidget(dialog)

    index = dialog.provider_mode_combo.findData(AiProviderMode.LOCAL_BUNDLED)
    dialog.provider_mode_combo.setCurrentIndex(index)

    assert not dialog.timeout_spin.isEnabled()
    assert not dialog.test_button.isEnabled()
    assert "BASE" in dialog.status_label.text()
    with pytest.raises(ValueError, match="unavailable"):
        dialog.settings_value()
