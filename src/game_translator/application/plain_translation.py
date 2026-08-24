from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol

from game_translator.domain.translation import (
    TranslationCorrelation,
    TranslationError,
    TranslationStage,
)

PLAIN_TRANSLATION_MAX_CHARS = 4096
PLAIN_SOURCE_MAX_CHARS = 16_384
_HANGUL_PATTERN = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
_TEMPLATE_TOKEN_PATTERN = re.compile(
    r"<start_of_turn>|<end_of_turn>|<\|[^<>\r\n]{1,64}\|>",
    re.IGNORECASE,
)


class PlainTranslationValidationError(TranslationError):
    """A completed plain response is not a safe Korean translation."""


def _non_negative_ms(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be a finite non-negative number.")
    return numeric


@dataclass(frozen=True, slots=True)
class PlainTranslationTimings:
    """Monotonic timings for one completed plain streaming request."""

    first_delta_ms: float
    first_preview_ms: float | None
    stream_ms: float
    validation_ms: float
    total_ms: float

    def __post_init__(self) -> None:
        first_delta_ms = _non_negative_ms(self.first_delta_ms, "first_delta_ms")
        first_preview_ms = (
            None
            if self.first_preview_ms is None
            else _non_negative_ms(self.first_preview_ms, "first_preview_ms")
        )
        stream_ms = _non_negative_ms(self.stream_ms, "stream_ms")
        validation_ms = _non_negative_ms(self.validation_ms, "validation_ms")
        total_ms = _non_negative_ms(self.total_ms, "total_ms")
        if first_delta_ms > stream_ms:
            raise ValueError("first_delta_ms must not exceed stream_ms.")
        if first_preview_ms is not None:
            if first_preview_ms < first_delta_ms:
                raise ValueError(
                    "first_preview_ms must not precede first_delta_ms."
                )
            if first_preview_ms > stream_ms:
                raise ValueError("first_preview_ms must not exceed stream_ms.")
        if stream_ms + validation_ms > total_ms + 1e-9:
            raise ValueError(
                "stream_ms and validation_ms must fit within total_ms."
            )
        object.__setattr__(self, "first_delta_ms", first_delta_ms)
        object.__setattr__(self, "first_preview_ms", first_preview_ms)
        object.__setattr__(self, "stream_ms", stream_ms)
        object.__setattr__(self, "validation_ms", validation_ms)
        object.__setattr__(self, "total_ms", total_ms)


@dataclass(frozen=True, slots=True)
class PlainTranslationPreview:
    """Unvalidated cumulative text for a correlation-checked plain stream."""

    correlation: TranslationCorrelation
    translation: str
    first_delta_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(self.translation, str) or not self.translation:
            raise ValueError("translation must be non-empty text.")
        object.__setattr__(
            self,
            "first_delta_ms",
            _non_negative_ms(self.first_delta_ms, "first_delta_ms"),
        )


class PlainTranslationPreviewSink(Protocol):
    """Receive provisional text and clear it when a request is discarded."""

    def update(self, preview: PlainTranslationPreview) -> None: ...

    def clear(self, correlation: TranslationCorrelation) -> None: ...


def _normalized_for_comparison(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value)
    return re.sub(r"\s+", " ", normalized).strip().casefold()


def validate_plain_source(source_text: str) -> str:
    """Validate one source-text value without changing what the model will see."""

    if not isinstance(source_text, str):
        raise TypeError("source_text must be a string.")
    if not source_text.strip():
        raise ValueError("source_text must not be empty.")
    if len(source_text) > PLAIN_SOURCE_MAX_CHARS:
        raise ValueError("source_text exceeds the size limit.")
    if _TEMPLATE_TOKEN_PATTERN.search(source_text):
        raise ValueError("source_text contains a provider template token.")
    return source_text


def validate_plain_translation(source_text: str, output: str) -> str:
    """Return a stripped plain translation after fail-closed content checks."""

    validate_plain_source(source_text)
    if not isinstance(output, str):
        raise TypeError("output must be a string.")
    translation = output.strip()
    if not translation:
        raise PlainTranslationValidationError("plain translation is empty")
    if len(translation) > PLAIN_TRANSLATION_MAX_CHARS:
        raise PlainTranslationValidationError(
            "plain translation exceeds the size limit"
        )
    if not _HANGUL_PATTERN.search(translation):
        raise PlainTranslationValidationError(
            "plain translation must contain Korean text"
        )
    if _TEMPLATE_TOKEN_PATTERN.search(translation):
        raise PlainTranslationValidationError(
            "plain translation contains a provider template token"
        )
    normalized_source = _normalized_for_comparison(source_text)
    normalized_translation = _normalized_for_comparison(translation)
    if normalized_source == normalized_translation or (
        len(normalized_source) >= 4
        and normalized_source in normalized_translation
    ):
        raise PlainTranslationValidationError(
            "plain translation copied the source text"
        )
    return translation


@dataclass(frozen=True, slots=True)
class PlainTranslationResult:
    correlation: TranslationCorrelation
    translation: str
    timings: PlainTranslationTimings

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if self.correlation.stage is not TranslationStage.STAGE_1:
            raise ValueError("plain translation requires a STAGE_1 correlation.")
        if len(self.correlation.regions) != 1:
            raise ValueError("plain translation requires exactly one correlated region.")
        if not isinstance(self.translation, str) or not self.translation.strip():
            raise ValueError("translation must be a non-empty string.")
        if not isinstance(self.timings, PlainTranslationTimings):
            raise TypeError("timings must be PlainTranslationTimings.")

    @property
    def region_id(self) -> str:
        return self.correlation.regions[0].region_id

    @property
    def sentence_id(self) -> str:
        return self.correlation.regions[0].sentence_id


__all__ = [
    "PLAIN_SOURCE_MAX_CHARS",
    "PLAIN_TRANSLATION_MAX_CHARS",
    "PlainTranslationPreview",
    "PlainTranslationPreviewSink",
    "PlainTranslationResult",
    "PlainTranslationTimings",
    "PlainTranslationValidationError",
    "validate_plain_source",
    "validate_plain_translation",
]
