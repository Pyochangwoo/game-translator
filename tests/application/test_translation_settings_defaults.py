from __future__ import annotations

import pytest

from game_translator.application.translation_settings import (
    TranslationSettingsDefaults,
)
from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
    AiProviderKind,
)


@pytest.mark.parametrize(
    ("base_url", "model"),
    (
        (
            "http://127.0.0.1:18081/v1/chat/completions",
            BUNDLED_LOCAL_MODEL_ALIAS,
        ),
        (BUNDLED_LOCAL_CHAT_COMPLETIONS_URL, "other-model"),
    ),
)
def test_bundled_defaults_fail_before_repository_for_nonfixed_endpoint_or_alias(
    base_url: str,
    model: str,
) -> None:
    with pytest.raises(
        ValueError,
        match="fixed local endpoint and model alias",
    ):
        TranslationSettingsDefaults(
            base_url,
            model,
            provider=AiProviderKind.LOCAL_BUNDLED,
        )


def test_bundled_defaults_accept_only_the_domain_fixed_endpoint_and_alias() -> None:
    defaults = TranslationSettingsDefaults(
        BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
        BUNDLED_LOCAL_MODEL_ALIAS,
        provider=AiProviderKind.LOCAL_BUNDLED,
    )

    assert defaults.provider is AiProviderKind.LOCAL_BUNDLED
    assert defaults.base_url == BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
    assert defaults.model == BUNDLED_LOCAL_MODEL_ALIAS
