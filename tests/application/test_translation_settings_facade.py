from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from game_translator.application.translation_settings import (
    ManageProfileTranslationSettings,
    TranslationSettingsDefaults,
)
from game_translator.application.translation_settings_facade import (
    SecretUpdate,
    SecretUpdateKind,
    TranslationSettingsFacade,
)
from game_translator.application.translation_settings_runtime import (
    ActiveTranslationSettings,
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

PROFILE_ID = "11111111-1111-4111-8111-111111111111"


def _ai(profile_id: str, name: str, tokens: int) -> AiProviderProfile:
    return AiProviderProfile(
        profile_id,
        name,
        AiProviderKind.OPENAI_COMPATIBLE,
        "https://example.com/v1/chat/completions",
        "model",
        10_000,
        tokens,
        0.7,
        TokenLimitField.MAX_COMPLETION_TOKENS,
        f"GameTranslator/{profile_id}",
        True,
    )


def _settings() -> ProfileTranslationSettings:
    now = datetime(2026, 8, 24, tzinfo=UTC)
    return ProfileTranslationSettings(
        PROFILE_ID,
        _ai("22222222-2222-4222-8222-222222222222", "fast", 64),
        _ai("33333333-3333-4333-8333-333333333333", "detail", 1024),
        PromptProfile(
            "44444444-4444-4444-8444-444444444444",
            "prompt",
            1,
        ),
        GlossaryDocument(
            "55555555-5555-4555-8555-555555555555",
            PROFILE_ID,
            "glossary",
            1,
            GLOSSARY_NORMALIZATION_VERSION,
            (),
        ),
        now,
        now,
    )


class FakeRepository:
    def __init__(self, settings: ProfileTranslationSettings) -> None:
        self.settings = settings

    def load(self, _profile_id):
        return self.settings

    def get_or_create(self, _profile_id, _defaults):
        return self.settings

    def save_ai_prompt(self, _profile_id, fast, detail, prompt):
        self.settings = replace(
            self.settings,
            fast_ai=fast,
            detail_ai=detail,
            prompt=replace(prompt, version=prompt.version + 1),
        )
        return self.settings

    def upsert_glossary_entry(self, *_args):
        return self.settings

    def delete_glossary_entry(self, *_args):
        return self.settings

    def import_glossary_entries(self, *_args):
        return self.settings


class FakeSecretStore:
    available = True

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.read_calls: list[str] = []

    def read(self, credential_id: str) -> str | None:
        self.read_calls.append(credential_id)
        return self.values.get(credential_id)

    def write(self, credential_id: str, secret: str) -> None:
        self.values[credential_id] = secret

    def delete(self, credential_id: str) -> bool:
        return self.values.pop(credential_id, None) is not None


class FakeContextRepository:
    def __init__(self) -> None:
        self.settings = ContextSettings()

    def load(self, _profile_id: str) -> ContextSettings:
        return self.settings

    def save(self, _profile_id: str, settings: ContextSettings) -> None:
        self.settings = settings

    def delete(self, _profile_id: str) -> bool:
        return False


def test_facade_updates_active_snapshot_and_keeps_secret_out_of_view() -> None:
    initial = _settings()
    repository = FakeRepository(initial)
    active = ActiveTranslationSettings(initial)
    secrets = FakeSecretStore()
    facade = TranslationSettingsFacade(
        ManageProfileTranslationSettings(repository),
        active,
        secrets,
        TranslationSettingsDefaults(
            "https://example.com/v1/chat/completions",
            "model",
        ),
    )

    view = facade.save_ai_prompt(
        PROFILE_ID,
        replace(initial.fast_ai, model="fast-v2"),
        initial.detail_ai,
        replace(initial.prompt, stage1_custom_prompt="초급 중심"),
        SecretUpdate(SecretUpdateKind.REPLACE, "secret-key"),
    )

    assert active.current().fast_ai.model == "fast-v2"
    assert view.fast_secret_present is True
    assert not hasattr(view, "secret")
    assert "secret-key" not in repr(view)
    assert secrets.values[initial.fast_ai.credential_id] == "secret-key"


def test_facade_persists_context_and_applies_active_snapshot() -> None:
    initial = _settings()
    contexts = FakeContextRepository()
    applied: list[tuple[str, ContextSettings]] = []
    facade = TranslationSettingsFacade(
        ManageProfileTranslationSettings(FakeRepository(initial)),
        ActiveTranslationSettings(initial),
        FakeSecretStore(),
        TranslationSettingsDefaults(
            "https://example.com/v1/chat/completions",
            "model",
        ),
        contexts,
        lambda profile_id, settings: applied.append((profile_id, settings)),
    )
    updated = ContextSettings(
        previous_sentence_count=5,
        token_budget=900,
        include_previous_translation=True,
        inactivity_reset_minutes=10,
    )

    view = facade.save_context(PROFILE_ID, updated)

    assert view.context_settings == updated
    assert contexts.settings == updated
    assert applied == [(PROFILE_ID, updated)]


def test_facade_does_not_read_or_replace_credentials_for_bundled_profiles() -> None:
    initial = _settings()
    local_fast = replace(
        initial.fast_ai,
        provider=AiProviderKind.LOCAL_BUNDLED,
        base_url=BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        model=BUNDLED_LOCAL_MODEL_ALIAS,
    )
    local_detail = replace(
        initial.detail_ai,
        provider=AiProviderKind.LOCAL_BUNDLED,
        base_url=BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        model=BUNDLED_LOCAL_MODEL_ALIAS,
    )
    local_settings = replace(
        initial,
        fast_ai=local_fast,
        detail_ai=local_detail,
    )
    repository = FakeRepository(local_settings)
    secrets = FakeSecretStore()
    secrets.values[local_fast.credential_id] = "retained-fast-secret"
    secrets.values[local_detail.credential_id] = "retained-detail-secret"
    facade = TranslationSettingsFacade(
        ManageProfileTranslationSettings(repository),
        ActiveTranslationSettings(local_settings),
        secrets,
        TranslationSettingsDefaults(
            "https://example.com/v1/chat/completions",
            "model",
        ),
    )

    view = facade.view_for_snapshot(local_settings, ContextSettings())
    saved_view = facade.save_ai_prompt(
        PROFILE_ID,
        local_fast,
        local_detail,
        initial.prompt,
        SecretUpdate(SecretUpdateKind.REPLACE, "must-be-ignored"),
        SecretUpdate(SecretUpdateKind.REPLACE, "must-also-be-ignored"),
    )

    assert not view.fast_secret_present
    assert not view.detail_secret_present
    assert not saved_view.fast_secret_present
    assert not saved_view.detail_secret_present
    assert secrets.read_calls == []
    assert secrets.values == {
        local_fast.credential_id: "retained-fast-secret",
        local_detail.credential_id: "retained-detail-secret",
    }
