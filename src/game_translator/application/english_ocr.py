from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from game_translator.domain.ocr import OcrLine

AUTOMATIC_ENGLISH_CONFIDENCE_FLOOR = 0.50
AMBIGUOUS_SINGLETON_CONFIDENCE = 0.90
_SINGLETON_ENGLISH_PUNCTUATION = frozenset(
    ".,!?;:'\"-\u2013\u2014\u2026()[]{}\u2018\u2019\u201c\u201d"
)


class EnglishOcrDecision(StrEnum):
    ACCEPTED = "ACCEPTED"
    WEAK = "WEAK"
    REJECTED = "REJECTED"


class EnglishOcrReason(StrEnum):
    STRONG_LATIN = "STRONG_LATIN"
    AMBIGUOUS_SINGLETON = "AMBIGUOUS_SINGLETON"
    EMPTY = "EMPTY"
    LOW_CONFIDENCE = "LOW_CONFIDENCE"
    UNSUPPORTED_SCRIPT = "UNSUPPORTED_SCRIPT"
    NO_LATIN_EVIDENCE = "NO_LATIN_EVIDENCE"
    INSUFFICIENT_LATIN_EVIDENCE = "INSUFFICIENT_LATIN_EVIDENCE"


@dataclass(frozen=True, slots=True)
class EnglishOcrAcceptance:
    decision: EnglishOcrDecision
    reason: EnglishOcrReason
    normalized_key: str
    effective_confidence_threshold: float
    mean_confidence: float | None


def effective_automatic_ocr_confidence(profile_threshold: float) -> float:
    if isinstance(profile_threshold, bool) or not isinstance(
        profile_threshold,
        (int, float),
    ):
        raise TypeError("profile_threshold must be a number.")
    numeric = float(profile_threshold)
    if not math.isfinite(numeric) or not 0 <= numeric <= 1:
        raise ValueError("profile_threshold must be between zero and one.")
    return max(numeric, AUTOMATIC_ENGLISH_CONFIDENCE_FLOOR)


def _is_plain_ambiguous_singleton(text: str, singleton: str) -> bool:
    payload: list[str] = []
    for character in text:
        if character.isspace() or character in _SINGLETON_ENGLISH_PUNCTUATION:
            continue
        if (
            unicodedata.category(character).startswith("L")
            and "LATIN" in unicodedata.name(character, "")
        ):
            payload.append(unicodedata.normalize("NFKC", character))
            continue
        return False
    return len(payload) == 1 and payload[0].casefold() == singleton


def assess_automatic_english_ocr(
    text: str,
    lines: tuple[OcrLine, ...],
    *,
    profile_confidence_threshold: float,
) -> EnglishOcrAcceptance:
    """Classify automatic screen OCR without changing the model-bound source text."""

    if not isinstance(text, str):
        raise TypeError("text must be a string.")
    if not isinstance(lines, tuple) or any(not isinstance(line, OcrLine) for line in lines):
        raise TypeError("lines must be a tuple of OcrLine values.")
    threshold = effective_automatic_ocr_confidence(profile_confidence_threshold)
    normalized = " ".join(unicodedata.normalize("NFKC", text).split())
    normalized_key = normalized.casefold()
    mean_confidence = (
        sum(line.confidence for line in lines) / len(lines) if lines else None
    )

    def result(
        decision: EnglishOcrDecision,
        reason: EnglishOcrReason,
    ) -> EnglishOcrAcceptance:
        return EnglishOcrAcceptance(
            decision=decision,
            reason=reason,
            normalized_key=normalized_key,
            effective_confidence_threshold=threshold,
            mean_confidence=mean_confidence,
        )

    if not normalized or not lines:
        return result(EnglishOcrDecision.REJECTED, EnglishOcrReason.EMPTY)
    if any(line.confidence < threshold for line in lines):
        return result(
            EnglishOcrDecision.REJECTED,
            EnglishOcrReason.LOW_CONFIDENCE,
        )

    raw_latin_letters = tuple(
        character
        for character in text
        if unicodedata.category(character).startswith("L")
        and "LATIN" in unicodedata.name(character, "")
    )
    if len(raw_latin_letters) == 1:
        raw_singleton = unicodedata.normalize(
            "NFKC",
            raw_latin_letters[0],
        ).casefold()
        if raw_singleton in {"a", "i"} and not _is_plain_ambiguous_singleton(
            text,
            raw_singleton,
        ):
            return result(
                EnglishOcrDecision.REJECTED,
                EnglishOcrReason.INSUFFICIENT_LATIN_EVIDENCE,
            )

    latin_letters: list[str] = []
    previous_was_latin = False
    for character in normalized:
        category = unicodedata.category(character)
        if category.startswith("L"):
            if "LATIN" not in unicodedata.name(character, ""):
                return result(
                    EnglishOcrDecision.REJECTED,
                    EnglishOcrReason.UNSUPPORTED_SCRIPT,
                )
            latin_letters.append(character)
            previous_was_latin = True
        elif category.startswith("M"):
            if not previous_was_latin:
                return result(
                    EnglishOcrDecision.REJECTED,
                    EnglishOcrReason.UNSUPPORTED_SCRIPT,
                )
        else:
            previous_was_latin = False

    if not latin_letters:
        return result(
            EnglishOcrDecision.REJECTED,
            EnglishOcrReason.NO_LATIN_EVIDENCE,
        )
    if not raw_latin_letters:
        return result(
            EnglishOcrDecision.REJECTED,
            EnglishOcrReason.NO_LATIN_EVIDENCE,
        )
    if len(latin_letters) >= 2:
        if len(raw_latin_letters) >= 2:
            return result(
                EnglishOcrDecision.ACCEPTED,
                EnglishOcrReason.STRONG_LATIN,
            )
        return result(
            EnglishOcrDecision.REJECTED,
            EnglishOcrReason.INSUFFICIENT_LATIN_EVIDENCE,
        )

    singleton = latin_letters[0].casefold()
    if (
        singleton in {"a", "i"}
        and _is_plain_ambiguous_singleton(text, singleton)
        and mean_confidence is not None
        and mean_confidence >= AMBIGUOUS_SINGLETON_CONFIDENCE
    ):
        return result(
            EnglishOcrDecision.WEAK,
            EnglishOcrReason.AMBIGUOUS_SINGLETON,
        )
    return result(
        EnglishOcrDecision.REJECTED,
        EnglishOcrReason.INSUFFICIENT_LATIN_EVIDENCE,
    )


__all__ = [
    "AMBIGUOUS_SINGLETON_CONFIDENCE",
    "AUTOMATIC_ENGLISH_CONFIDENCE_FLOOR",
    "EnglishOcrAcceptance",
    "EnglishOcrDecision",
    "EnglishOcrReason",
    "assess_automatic_english_ocr",
    "effective_automatic_ocr_confidence",
]
