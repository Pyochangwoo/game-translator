from __future__ import annotations

import pytest

from game_translator.application.english_ocr import (
    EnglishOcrDecision,
    EnglishOcrReason,
    assess_automatic_english_ocr,
    effective_automatic_ocr_confidence,
)
from game_translator.domain.ocr import OcrBounds, OcrLine


def _lines(text: str, *confidences: float) -> tuple[OcrLine, ...]:
    return tuple(
        OcrLine(
            text if index == 0 else "line",
            confidence,
            OcrBounds(0, index * 12, 40, index * 12 + 10),
        )
        for index, confidence in enumerate(confidences)
    )


@pytest.mark.parametrize(
    "text",
    (
        "I choose Pokemon.",
        "I choose Pok\u00e9mon.",
        "Pok\u00e9mon\u2019s Caf\u00e9",
        "\uff28\uff45\uff4c\uff4c\uff4f \uff30\uff4f\uff4b\uff45\uff4d\uff4f\uff4e!",
        "No. 25!",
        "Psst...",
        "Hmm!",
    ),
)
def test_accepts_ascii_and_extended_latin_english(text: str) -> None:
    result = assess_automatic_english_ocr(
        text,
        _lines(text, 0.8),
        profile_confidence_threshold=0.2,
    )

    assert result.decision is EnglishOcrDecision.ACCEPTED
    assert result.reason is EnglishOcrReason.STRONG_LATIN
    assert result.effective_confidence_threshold == 0.5


@pytest.mark.parametrize("text", ("A", "I", "A!", "I..."))
def test_a_and_i_are_weak_only_at_high_confidence(text: str) -> None:
    accepted = assess_automatic_english_ocr(
        text,
        _lines(text, 0.9),
        profile_confidence_threshold=0.5,
    )
    rejected = assess_automatic_english_ocr(
        text,
        _lines(text, 0.89),
        profile_confidence_threshold=0.5,
    )

    assert accepted.decision is EnglishOcrDecision.WEAK
    assert accepted.reason is EnglishOcrReason.AMBIGUOUS_SINGLETON
    assert rejected.decision is EnglishOcrDecision.REJECTED
    assert rejected.reason is EnglishOcrReason.INSUFFICIENT_LATIN_EVIDENCE


@pytest.mark.parametrize(
    "text",
    (
        "A 123",
        "I \u2764\ufe0f",
        "A+",
        "I\u2122",
        "A\U0001f3ae",
    ),
)
def test_a_and_i_reject_non_sentence_punctuation_payload(text: str) -> None:
    result = assess_automatic_english_ocr(
        text,
        _lines(text, 0.99),
        profile_confidence_threshold=0.5,
    )

    assert result.decision is EnglishOcrDecision.REJECTED
    assert result.reason is EnglishOcrReason.INSUFFICIENT_LATIN_EVIDENCE


@pytest.mark.parametrize(
    "text",
    (
        "\u6f22\u5b57",
        "\u30dd\u30b1\u30e2\u30f3",
        "\ud55c\uae00",
        "\u041f\u043e\u043a\u0435\u043c\u043e\u043d",
        "Hello \u6f22",
    ),
)
def test_rejects_non_latin_and_mixed_script_candidates(text: str) -> None:
    result = assess_automatic_english_ocr(
        text,
        _lines(text, 0.99),
        profile_confidence_threshold=0.5,
    )

    assert result.decision is EnglishOcrDecision.REJECTED
    assert result.reason is EnglishOcrReason.UNSUPPORTED_SCRIPT


@pytest.mark.parametrize("text", ("123!?", "...", "\U0001f3ae\u2728"))
def test_rejects_digit_and_symbol_only_candidates(text: str) -> None:
    result = assess_automatic_english_ocr(
        text,
        _lines(text, 0.99),
        profile_confidence_threshold=0.5,
    )

    assert result.decision is EnglishOcrDecision.REJECTED
    assert result.reason is EnglishOcrReason.NO_LATIN_EVIDENCE


@pytest.mark.parametrize(
    "text",
    (
        "\u2122",
        "\u24b6",
        "\u2139",
        "\u2163",
        "\U0001d400",
    ),
)
def test_rejects_nfkc_compatibility_symbols_as_latin_evidence(text: str) -> None:
    result = assess_automatic_english_ocr(
        text,
        _lines(text, 0.99),
        profile_confidence_threshold=0.5,
    )

    assert result.decision is EnglishOcrDecision.REJECTED
    assert result.reason is EnglishOcrReason.NO_LATIN_EVIDENCE


def test_rejects_if_any_included_line_is_below_effective_confidence() -> None:
    result = assess_automatic_english_ocr(
        "Hello world",
        _lines("Hello", 0.9, 0.49),
        profile_confidence_threshold=0.2,
    )

    assert result.decision is EnglishOcrDecision.REJECTED
    assert result.reason is EnglishOcrReason.LOW_CONFIDENCE


def test_normalizes_only_the_comparison_key() -> None:
    text = "  \uff30\uff4f\uff4b\uff45\uff4d\uff4f\uff4e   Caf\u00e9  "
    result = assess_automatic_english_ocr(
        text,
        _lines(text, 0.9),
        profile_confidence_threshold=0.8,
    )

    assert result.decision is EnglishOcrDecision.ACCEPTED
    assert result.normalized_key == "pokemon caf\u00e9"


def test_effective_threshold_never_drops_below_automatic_floor() -> None:
    assert effective_automatic_ocr_confidence(0.0) == 0.5
    assert effective_automatic_ocr_confidence(0.75) == 0.75

    with pytest.raises(TypeError):
        effective_automatic_ocr_confidence(True)
    with pytest.raises(ValueError):
        effective_automatic_ocr_confidence(1.01)
