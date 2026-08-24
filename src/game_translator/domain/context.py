from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from enum import StrEnum

from game_translator.domain.models import RegionType

CONTEXT_POLICY_VERSION = "DIALOGUE_CONTEXT_V1"
CONTEXT_NORMALIZATION_VERSION = "NFKC_WS_CASEFOLD_V1"
CONTEXT_SOURCE_MAX_CHARS = 16_384
CONTEXT_TRANSLATION_MAX_CHARS = 4_096

_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value or value != value.strip():
        raise ValueError(f"{field_name} must be non-empty without surrounding whitespace.")
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


def normalize_context_display_text(value: str) -> str:
    """Collapse OCR whitespace while preserving display-significant letter case."""

    if not isinstance(value, str):
        raise TypeError("value must be a string.")
    normalized = unicodedata.normalize("NFKC", value)
    return re.sub(r"\s+", " ", normalized).strip()


def normalize_context_text(value: str) -> str:
    """Return the stable case-insensitive OCR duplicate and hash key."""

    return normalize_context_display_text(value).casefold()


class ContextResetReason(StrEnum):
    PROFILE_CHANGED = "PROFILE_CHANGED"
    SESSION_CHANGED = "SESSION_CHANGED"
    MANUAL = "MANUAL"
    INACTIVITY_TIMEOUT = "INACTIVITY_TIMEOUT"


class ContextRecordOutcome(StrEnum):
    ADDED = "ADDED"
    DUPLICATE = "DUPLICATE"
    INELIGIBLE = "INELIGIBLE"
    STALE = "STALE"


@dataclass(frozen=True, slots=True)
class ContextSettings:
    """Profile-owned selection limits; sentence history remains memory-only."""

    enabled: bool = True
    previous_sentence_count: int = 3
    token_budget: int = 700
    include_previous_translation: bool = False
    inactivity_reset_minutes: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")
        if isinstance(self.previous_sentence_count, bool) or not isinstance(
            self.previous_sentence_count, int
        ):
            raise TypeError("previous_sentence_count must be an integer.")
        if not 0 <= self.previous_sentence_count <= 10:
            raise ValueError("previous_sentence_count must be between 0 and 10.")
        if isinstance(self.token_budget, bool) or not isinstance(self.token_budget, int):
            raise TypeError("token_budget must be an integer.")
        if not 1 <= self.token_budget <= 1_200:
            raise ValueError("token_budget must be between 1 and 1200.")
        if not isinstance(self.include_previous_translation, bool):
            raise TypeError("include_previous_translation must be a boolean.")
        if isinstance(self.inactivity_reset_minutes, bool) or not isinstance(
            self.inactivity_reset_minutes, int
        ):
            raise TypeError("inactivity_reset_minutes must be an integer.")
        if self.inactivity_reset_minutes != 0 and not (
            1 <= self.inactivity_reset_minutes <= 1_440
        ):
            raise ValueError(
                "inactivity_reset_minutes must be 0 or between 1 and 1440."
            )


@dataclass(frozen=True, slots=True)
class ContextSentence:
    """One validated Dialogue result eligible for the in-memory context buffer."""

    profile_id: str
    session_id: str
    capture_group_id: str
    region_id: str
    sentence_id: str
    region_type: RegionType
    source_text: str = field(repr=False)
    translation: str = field(repr=False)
    observed_at_ns: int
    estimated_context_tokens: int | None = None
    region_enabled: bool = True
    context_enabled: bool = True

    def __post_init__(self) -> None:
        for field_name in (
            "profile_id",
            "session_id",
            "capture_group_id",
            "region_id",
            "sentence_id",
        ):
            _required_text(getattr(self, field_name), field_name)
        if not isinstance(self.region_type, RegionType):
            raise TypeError("region_type must be RegionType.")
        if not isinstance(self.source_text, str):
            raise TypeError("source_text must be a string.")
        if not self.source_text.strip():
            raise ValueError("source_text must not be empty.")
        if len(self.source_text) > CONTEXT_SOURCE_MAX_CHARS:
            raise ValueError("source_text exceeds the size limit.")
        if not isinstance(self.translation, str):
            raise TypeError("translation must be a string.")
        if not self.translation.strip():
            raise ValueError("translation must not be empty.")
        if len(self.translation) > CONTEXT_TRANSLATION_MAX_CHARS:
            raise ValueError("translation exceeds the size limit.")
        if isinstance(self.observed_at_ns, bool) or not isinstance(self.observed_at_ns, int):
            raise TypeError("observed_at_ns must be an integer.")
        if self.observed_at_ns < 0:
            raise ValueError("observed_at_ns must be non-negative.")
        if self.estimated_context_tokens is not None:
            if isinstance(self.estimated_context_tokens, bool) or not isinstance(
                self.estimated_context_tokens, int
            ):
                raise TypeError("estimated_context_tokens must be an integer or None.")
            if self.estimated_context_tokens < 1:
                raise ValueError("estimated_context_tokens must be positive.")
        if not isinstance(self.region_enabled, bool):
            raise TypeError("region_enabled must be a boolean.")
        if not isinstance(self.context_enabled, bool):
            raise TypeError("context_enabled must be a boolean.")

    @property
    def normalized_source(self) -> str:
        return normalize_context_text(self.source_text)

    @property
    def normalized_translation(self) -> str:
        return normalize_context_text(self.translation)


@dataclass(frozen=True, slots=True)
class ContextSelection:
    """Ordered context plus app-local provenance for one model request."""

    profile_id: str
    session_id: str
    entries: tuple[ContextSentence, ...]
    context_hash: str
    estimated_tokens: int
    generation: int
    include_previous_translation: bool = False
    reset_reason: ContextResetReason | None = None
    policy_version: str = CONTEXT_POLICY_VERSION

    def __post_init__(self) -> None:
        _required_text(self.profile_id, "profile_id")
        _required_text(self.session_id, "session_id")
        _required_text(self.policy_version, "policy_version")
        if not isinstance(self.entries, tuple):
            raise TypeError("entries must be a tuple.")
        if any(not isinstance(entry, ContextSentence) for entry in self.entries):
            raise TypeError("entries must contain ContextSentence values.")
        if any(
            entry.profile_id != self.profile_id or entry.session_id != self.session_id
            for entry in self.entries
        ):
            raise ValueError("entries must belong to the selection profile and session.")
        if not isinstance(self.context_hash, str) or not _SHA256_PATTERN.fullmatch(
            self.context_hash
        ):
            raise ValueError("context_hash must be a lowercase SHA-256 hex digest.")
        if isinstance(self.estimated_tokens, bool) or not isinstance(
            self.estimated_tokens, int
        ):
            raise TypeError("estimated_tokens must be an integer.")
        if self.estimated_tokens < 0:
            raise ValueError("estimated_tokens must be non-negative.")
        if isinstance(self.generation, bool) or not isinstance(self.generation, int):
            raise TypeError("generation must be an integer.")
        if self.generation < 0:
            raise ValueError("generation must be non-negative.")
        if not isinstance(self.include_previous_translation, bool):
            raise TypeError("include_previous_translation must be a boolean.")
        if self.reset_reason is not None and not isinstance(
            self.reset_reason, ContextResetReason
        ):
            raise TypeError("reset_reason must be ContextResetReason or None.")

    @property
    def selected_sentence_count(self) -> int:
        return len(self.entries)


__all__ = [
    "CONTEXT_NORMALIZATION_VERSION",
    "CONTEXT_POLICY_VERSION",
    "CONTEXT_SOURCE_MAX_CHARS",
    "CONTEXT_TRANSLATION_MAX_CHARS",
    "ContextRecordOutcome",
    "ContextResetReason",
    "ContextSelection",
    "ContextSentence",
    "ContextSettings",
    "normalize_context_display_text",
    "normalize_context_text",
]
