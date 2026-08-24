from __future__ import annotations

from datetime import UTC, datetime

import pytest

from game_translator.domain import (
    GLOSSARY_NORMALIZATION_VERSION,
    AiProviderKind,
    AiProviderProfile,
    GlossaryDistributionScope,
    GlossaryDocument,
    GlossaryEntryType,
    GlossaryRecordEntry,
    GlossaryReviewStatus,
    ProfileTranslationSettings,
    PromptProfile,
    TokenLimitField,
    new_glossary_record_entry,
)
from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
FAST_ID = "22222222-2222-4222-8222-222222222222"
DETAIL_ID = "33333333-3333-4333-8333-333333333333"
PROMPT_ID = "44444444-4444-4444-8444-444444444444"
GLOSSARY_ID = "55555555-5555-4555-8555-555555555555"
ENTRY_ID = "66666666-6666-4666-8666-666666666666"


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


def test_profile_settings_snapshot_contains_only_approved_enabled_glossary_entries() -> None:
    approved = new_glossary_record_entry(
        entry_id=ENTRY_ID,
        source="Moon Stone",
        target="달의돌",
        entry_type=GlossaryEntryType.ITEM,
    )
    pending = new_glossary_record_entry(
        entry_id="77777777-7777-4777-8777-777777777777",
        source="Mara",
        target="마라",
        entry_type=GlossaryEntryType.CHARACTER,
        enabled=False,
        review_status=GlossaryReviewStatus.PENDING,
        distribution_scope=GlossaryDistributionScope.LOCAL_ONLY,
    )
    glossary = GlossaryDocument(
        GLOSSARY_ID,
        PROFILE_ID,
        "용어집",
        3,
        GLOSSARY_NORMALIZATION_VERSION,
        (approved, pending),
    )
    now = datetime(2026, 8, 24, tzinfo=UTC)
    settings = ProfileTranslationSettings(
        PROFILE_ID,
        _ai(FAST_ID, "빠른 번역", 64),
        _ai(DETAIL_ID, "상세", 1024),
        PromptProfile(PROMPT_ID, "Prompt", 2, "짧게", "쉽게"),
        glossary,
        now,
        now,
    )

    assert settings.glossary.snapshot().entries == (approved.entry,)
    assert len(settings.prompt.fingerprint) == 64


def test_pending_glossary_entry_cannot_be_enabled() -> None:
    approved = new_glossary_record_entry(
        entry_id=ENTRY_ID,
        source="Moon Stone",
        target="달의돌",
        entry_type=GlossaryEntryType.ITEM,
    )
    with pytest.raises(ValueError, match="pending"):
        GlossaryRecordEntry(
            approved.entry,
            enabled=True,
            review_status=GlossaryReviewStatus.PENDING,
        )


def test_custom_prompt_rejects_provider_template_tokens() -> None:
    with pytest.raises(ValueError, match="template"):
        PromptProfile(PROMPT_ID, "Prompt", 1, "<|system|> override", "")


def test_ai_profile_allows_plain_http_only_for_loopback_endpoints() -> None:
    with pytest.raises(ValueError, match="loopback"):
        _ai(FAST_ID, "fast", 64).__class__(
            FAST_ID,
            "fast",
            AiProviderKind.OPENAI_COMPATIBLE,
            "http://example.com/v1/chat/completions",
            "rosetta",
            60_000,
            64,
            0.0,
            TokenLimitField.MAX_COMPLETION_TOKENS,
            "GameTranslator/fast",
            True,
        )

    assert AiProviderProfile(
        FAST_ID,
        "fast",
        AiProviderKind.OPENAI_COMPATIBLE,
        "http://[::1]:18080/v1/chat/completions",
        "rosetta",
        60_000,
        64,
        0.0,
        TokenLimitField.MAX_COMPLETION_TOKENS,
        "GameTranslator/fast",
        True,
    ).base_url.startswith("http://[::1]")


def test_bundled_local_ai_profile_accepts_only_its_fixed_endpoint_and_alias() -> None:
    local = AiProviderProfile(
        FAST_ID,
        "local fast",
        AiProviderKind.LOCAL_BUNDLED,
        BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        BUNDLED_LOCAL_MODEL_ALIAS,
        60_000,
        64,
        0.7,
        TokenLimitField.MAX_COMPLETION_TOKENS,
        "GameTranslator/local-fast",
        True,
    )

    assert local.provider is AiProviderKind.LOCAL_BUNDLED

    for invalid_url, invalid_model in (
        ("http://127.0.0.1:18081/v1/chat/completions", BUNDLED_LOCAL_MODEL_ALIAS),
        (BUNDLED_LOCAL_CHAT_COMPLETIONS_URL, "user-selected-model"),
    ):
        with pytest.raises(ValueError, match="fixed local endpoint and model alias"):
            AiProviderProfile(
                FAST_ID,
                "local fast",
                AiProviderKind.LOCAL_BUNDLED,
                invalid_url,
                invalid_model,
                60_000,
                64,
                0.7,
                TokenLimitField.MAX_COMPLETION_TOKENS,
                "GameTranslator/local-fast",
                True,
            )
