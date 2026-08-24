from __future__ import annotations

import math
from dataclasses import fields

import pytest

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
    GlossaryRequestProvenance,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)


def _correlation() -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id="request-options",
        capture_group_id="capture-options",
        session_id="session-options",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("dialogue", "sentence-options"),),
    )


@pytest.mark.parametrize("temperature", [0, 0.7, 2])
def test_generation_options_accept_portable_temperature_range(
    temperature: float,
) -> None:
    options = ChatGenerationOptions(temperature=temperature)

    assert options.temperature == temperature


@pytest.mark.parametrize("temperature", [True, "0.7", object()])
def test_generation_options_reject_non_numeric_temperature(
    temperature: object,
) -> None:
    with pytest.raises(TypeError, match="temperature"):
        ChatGenerationOptions(temperature=temperature)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "temperature",
    [-0.01, 2.01, math.nan, math.inf, -math.inf],
)
def test_generation_options_reject_nonportable_temperature(
    temperature: float,
) -> None:
    with pytest.raises(ValueError, match="temperature"):
        ChatGenerationOptions(temperature=temperature)


@pytest.mark.parametrize("max_new_tokens", [1, 64, 2_147_483_647])
def test_generation_options_accept_positive_int32_token_limit(
    max_new_tokens: int,
) -> None:
    options = ChatGenerationOptions(max_new_tokens=max_new_tokens)

    assert options.max_new_tokens == max_new_tokens


@pytest.mark.parametrize("max_new_tokens", [True, 64.0, "64", object()])
def test_generation_options_reject_non_integer_token_limit(
    max_new_tokens: object,
) -> None:
    with pytest.raises(TypeError, match="max_new_tokens"):
        ChatGenerationOptions(max_new_tokens=max_new_tokens)  # type: ignore[arg-type]


@pytest.mark.parametrize("max_new_tokens", [0, -1, 2_147_483_648])
def test_generation_options_reject_out_of_range_token_limit(
    max_new_tokens: int,
) -> None:
    with pytest.raises(ValueError, match="max_new_tokens"):
        ChatGenerationOptions(max_new_tokens=max_new_tokens)


def test_request_keeps_legacy_positional_fields_before_optional_metadata() -> None:
    correlation = _correlation()
    messages = (ChatMessage(ChatRole.USER, "Translate this."),)

    legacy_positional = ChatCompletionRequest(correlation, messages, None, 1)
    configured = ChatCompletionRequest(
        correlation,
        messages,
        generation_options=ChatGenerationOptions(
            temperature=0.7,
            max_new_tokens=64,
        ),
    )

    assert [field.name for field in fields(ChatCompletionRequest)[-3:]] == [
        "generation_options",
        "glossary_provenance",
        "context_provenance",
    ]
    assert legacy_positional.repair_attempt == 1
    assert legacy_positional.generation_options is None
    assert configured.generation_options == ChatGenerationOptions(0.7, 64)


def test_request_rejects_unvalidated_generation_options() -> None:
    with pytest.raises(TypeError, match="generation_options"):
        ChatCompletionRequest(
            _correlation(),
            (ChatMessage(ChatRole.USER, "Translate this."),),
            generation_options={"temperature": 0.7},  # type: ignore[arg-type]
        )


def test_request_accepts_validated_local_glossary_provenance() -> None:
    provenance = GlossaryRequestProvenance(
        glossary_id="glossary-1",
        profile_id="profile-1",
        glossary_version=3,
        normalization_version="NFKC_WS_CASE_V1",
        selection_fingerprint="a" * 64,
        truncated=True,
    )

    request = ChatCompletionRequest(
        _correlation(),
        (ChatMessage(ChatRole.USER, "Translate this."),),
        glossary_provenance=provenance,
    )

    assert request.glossary_provenance is provenance


@pytest.mark.parametrize(
    ("changes", "error_type", "message"),
    [
        ({"glossary_id": ""}, ValueError, "glossary_id"),
        ({"profile_id": 1}, TypeError, "profile_id"),
        ({"glossary_version": True}, TypeError, "glossary_version"),
        ({"glossary_version": 0}, ValueError, "glossary_version"),
        ({"normalization_version": ""}, ValueError, "normalization_version"),
        ({"selection_fingerprint": "A" * 64}, ValueError, "SHA-256"),
        ({"truncated": 1}, TypeError, "truncated"),
    ],
)
def test_glossary_provenance_rejects_unvalidated_values(
    changes: dict[str, object],
    error_type: type[Exception],
    message: str,
) -> None:
    values: dict[str, object] = {
        "glossary_id": "glossary-1",
        "profile_id": "profile-1",
        "glossary_version": 3,
        "normalization_version": "NFKC_WS_CASE_V1",
        "selection_fingerprint": "a" * 64,
        "truncated": False,
    }
    values.update(changes)

    with pytest.raises(error_type, match=message):
        GlossaryRequestProvenance(**values)  # type: ignore[arg-type]


def test_request_rejects_unvalidated_glossary_provenance() -> None:
    with pytest.raises(TypeError, match="glossary_provenance"):
        ChatCompletionRequest(
            _correlation(),
            (ChatMessage(ChatRole.USER, "Translate this."),),
            glossary_provenance={"glossary_id": "glossary-1"},  # type: ignore[arg-type]
        )
