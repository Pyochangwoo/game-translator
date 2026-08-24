from __future__ import annotations

import re
import unicodedata
from enum import StrEnum

LEARNING_NORMALIZATION_VERSION = "NFKC_WS_CASE_V1"
LEARNING_TEXT_MAX_CHARS = 300

_WHITESPACE_PATTERN = re.compile(r"\s+")


class LearningDetailStatus(StrEnum):
    PENDING = "PENDING"
    COMPLETE = "COMPLETE"
    RELATED = "RELATED"


class LearningEventType(StrEnum):
    ENCOUNTERED = "ENCOUNTERED"
    DISCOVERED_RELATED = "DISCOVERED_RELATED"
    MARKED_UNKNOWN = "MARKED_UNKNOWN"
    UNMARKED = "UNMARKED"
    SENTENCE_DIFFICULT = "SENTENCE_DIFFICULT"
    DETAIL_GENERATED = "DETAIL_GENERATED"


class LearningRelationGeneratedBy(StrEnum):
    AI_STAGE_2 = "AI_STAGE_2"


def normalize_learning_text(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("value must be a string.")
    normalized = _WHITESPACE_PATTERN.sub(
        " ",
        unicodedata.normalize("NFKC", value),
    ).strip().casefold()
    if not normalized:
        raise ValueError("value must contain non-whitespace text.")
    if len(normalized) > LEARNING_TEXT_MAX_CHARS:
        raise ValueError(
            f"normalized learning text must not exceed {LEARNING_TEXT_MAX_CHARS} characters."
        )
    return normalized


__all__ = [
    "LEARNING_NORMALIZATION_VERSION",
    "LEARNING_TEXT_MAX_CHARS",
    "LearningDetailStatus",
    "LearningEventType",
    "LearningRelationGeneratedBy",
    "normalize_learning_text",
]
