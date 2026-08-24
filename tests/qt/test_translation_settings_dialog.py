from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import Qt

from game_translator.application.translation_settings_facade import (
    SecretUpdateKind,
    TranslationSettingsView,
)
from game_translator.domain import (
    GLOSSARY_NORMALIZATION_VERSION,
    AiProviderKind,
    AiProviderProfile,
    GlossaryDocument,
    ProfileTranslationSettings,
    PromptProfile,
    TokenLimitField,
)
from game_translator.domain.context import ContextSettings
from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)
from game_translator.presentation.qt.translation_settings_dialog import (
    TranslationSettingsDialog,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"


def _ai(profile_id: str, name: str, tokens: int) -> AiProviderProfile:
    return AiProviderProfile(
        profile_id,
        name,
        AiProviderKind.OPENAI_COMPATIBLE,
        "http://127.0.0.1:18080/v1/chat/completions",
        "rosetta",
        60_000,
        tokens,
        0.7,
        TokenLimitField.MAX_COMPLETION_TOKENS,
        f"GameTranslator/{profile_id}",
        True,
    )


def _view(*, credential_available: bool = True) -> TranslationSettingsView:
    now = datetime(2026, 8, 24, tzinfo=UTC)
    settings = ProfileTranslationSettings(
        PROFILE_ID,
        _ai("22222222-2222-4222-8222-222222222222", "빠른 번역", 64),
        _ai("33333333-3333-4333-8333-333333333333", "상세", 1024),
        PromptProfile(
            "44444444-4444-4444-8444-444444444444",
            "Prompt",
            1,
        ),
        GlossaryDocument(
            "55555555-5555-4555-8555-555555555555",
            PROFILE_ID,
            "용어집",
            1,
            GLOSSARY_NORMALIZATION_VERSION,
            (),
        ),
        now,
        now,
    )
    return TranslationSettingsView(
        settings,
        credential_available,
        False,
        False,
        ContextSettings(
            previous_sentence_count=4,
            token_budget=850,
            inactivity_reset_minutes=5,
        ),
    )


def test_dialog_has_ai_prompt_glossary_tabs_and_never_loads_secret_text(
    qtbot,
) -> None:
    dialog = TranslationSettingsDialog()
    qtbot.addWidget(dialog)
    assert dialog.profile_label.text() == "현재 창 Profile을 선택해 주세요."
    dialog.load_view(_view(), "Game Profile")

    assert [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())] == [
        "AI",
        "Prompt",
        "문맥",
        "용어집",
    ]
    assert dialog.fast_ai_widgets["secret"].text() == ""  # type: ignore[attr-defined]
    assert "원문" not in dialog.prompt_preview.toPlainText()

    dialog.stage1_prompt_edit.setPlainText("초급 표현을 우선해 주세요.")
    assert "초급 표현" in dialog.prompt_preview.toPlainText()
    fast, detail, prompt, fast_secret, detail_secret = dialog.ai_prompt_value()
    assert fast.max_new_tokens == 64
    assert detail.max_new_tokens == 1024
    assert prompt.stage1_custom_prompt == "초급 표현을 우선해 주세요."
    assert fast_secret.kind is detail_secret.kind is SecretUpdateKind.KEEP
    assert dialog.context_value() == ContextSettings(
        previous_sentence_count=4,
        token_budget=850,
        inactivity_reset_minutes=5,
    )

    with qtbot.waitSignal(dialog.ai_test_requested, timeout=1_000) as emitted:
        dialog.fast_ai_widgets["test"].click()  # type: ignore[attr-defined]
    assert emitted.args == ["fast"]

    with qtbot.waitSignal(dialog.context_save_requested, timeout=1_000):
        qtbot.mouseClick(dialog.save_context_button, Qt.MouseButton.LeftButton)


def test_dialog_api_key_change_is_ephemeral_and_pending_entry_is_disabled(qtbot) -> None:
    dialog = TranslationSettingsDialog()
    qtbot.addWidget(dialog)
    dialog.load_view(_view(), "Game Profile")
    secret_edit = dialog.fast_ai_widgets["secret"]
    qtbot.keyClicks(secret_edit, "temporary-secret")  # type: ignore[arg-type]
    _fast, _detail, _prompt, fast_secret, _detail_secret = dialog.ai_prompt_value()
    assert fast_secret.kind is SecretUpdateKind.REPLACE
    assert fast_secret.secret == "temporary-secret"
    assert "temporary-secret" not in repr(fast_secret)

    dialog.glossary_source_edit.setText("Mara")
    dialog.glossary_target_edit.setText("마라")
    dialog.glossary_approved_checkbox.setChecked(False)
    dialog.glossary_enabled_checkbox.setChecked(True)
    entry = dialog.glossary_entry_value()
    assert entry.enabled is False

    with qtbot.waitSignal(dialog.save_requested):
        qtbot.mouseClick(dialog.save_button, Qt.MouseButton.LeftButton)


def test_dialog_disables_secret_edit_when_credential_manager_is_unavailable(
    qtbot,
) -> None:
    dialog = TranslationSettingsDialog()
    qtbot.addWidget(dialog)
    dialog.load_view(_view(credential_available=False), "Game Profile")
    assert not dialog.fast_ai_widgets["secret"].isEnabled()
    assert "평문 저장 비활성" in dialog.fast_ai_widgets["secret_status"].text()


def test_dialog_roundtrips_bundled_provider_and_disables_secret_input(qtbot) -> None:
    dialog = TranslationSettingsDialog(bundled_local_available=True)
    qtbot.addWidget(dialog)
    external_view = _view()
    dialog.load_view(external_view, "Game Profile")
    widgets = dialog.fast_ai_widgets
    secret = widgets["secret"]
    qtbot.keyClicks(secret, "must-be-cleared")  # type: ignore[arg-type]

    provider = widgets["provider"]
    provider.setCurrentIndex(  # type: ignore[attr-defined]
        provider.findData(AiProviderKind.LOCAL_BUNDLED)  # type: ignore[attr-defined]
    )

    assert widgets["url"].text() == BUNDLED_LOCAL_CHAT_COMPLETIONS_URL  # type: ignore[attr-defined]
    assert widgets["model"].text() == BUNDLED_LOCAL_MODEL_ALIAS  # type: ignore[attr-defined]
    assert not widgets["url"].isEnabled()
    assert not widgets["model"].isEnabled()
    assert not secret.isEnabled()
    assert secret.text() == ""  # type: ignore[attr-defined]
    assert not widgets["clear_secret"].isEnabled()
    assert "API key 불필요" in widgets["secret_status"].text()

    fast, _detail, _prompt, fast_secret, _detail_secret = dialog.ai_prompt_value()
    assert fast.provider is AiProviderKind.LOCAL_BUNDLED
    assert fast.base_url == BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
    assert fast.model == BUNDLED_LOCAL_MODEL_ALIAS
    assert fast_secret.kind is SecretUpdateKind.KEEP

    local_view = replace(
        external_view,
        settings=replace(external_view.settings, fast_ai=fast),
    )
    dialog.load_view(local_view, "Game Profile")

    assert (
        AiProviderKind(widgets["provider"].currentData())  # type: ignore[attr-defined]
        is AiProviderKind.LOCAL_BUNDLED
    )
    assert dialog.ai_profile_value("fast").provider is AiProviderKind.LOCAL_BUNDLED
    assert "API key 불필요" in widgets["secret_status"].text()


def test_base_install_rejects_bundled_profile_provider(qtbot) -> None:
    dialog = TranslationSettingsDialog()
    qtbot.addWidget(dialog)
    dialog.load_view(_view(), "Game Profile")
    widgets = dialog.fast_ai_widgets
    provider = widgets["provider"]
    provider.setCurrentIndex(  # type: ignore[attr-defined]
        provider.findData(AiProviderKind.LOCAL_BUNDLED)  # type: ignore[attr-defined]
    )

    assert not widgets["test"].isEnabled()
    assert "BASE" in widgets["secret_status"].text()
    with pytest.raises(ValueError, match="unavailable"):
        dialog.ai_profile_value("fast")
