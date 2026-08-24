from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from game_translator.domain.context import ContextResetReason
from game_translator.domain.translation import (
    Stage1Result,
    Stage2Result,
    TextDelta,
    TranslationCorrelation,
    TranslationResult,
)


class ChatRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class GuardedCommitOutcome(StrEnum):
    COMMITTED = "COMMITTED"
    DATABASE_ONLY = "DATABASE_ONLY"
    CANCELLED = "CANCELLED"
    STALE = "STALE"
    COMMIT_FAILED = "COMMIT_FAILED"


class TranslationCommitOutcome(StrEnum):
    COMMITTED = "COMMITTED"
    DATABASE_ONLY = "DATABASE_ONLY"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: ChatRole
    content: str

    def __post_init__(self) -> None:
        if not isinstance(self.role, ChatRole):
            raise TypeError("role must be ChatRole.")
        if not isinstance(self.content, str):
            raise TypeError("content must be a string.")
        if not self.content.strip():
            raise ValueError("content must not be empty.")


@dataclass(frozen=True, slots=True)
class ChatGenerationOptions:
    """Provider-neutral controls for one chat completion."""

    temperature: float | None = None
    max_new_tokens: int | None = None

    def __post_init__(self) -> None:
        if self.temperature is not None:
            if isinstance(self.temperature, bool) or not isinstance(
                self.temperature, (int, float)
            ):
                raise TypeError("temperature must be a number or None.")
            try:
                finite = math.isfinite(self.temperature)
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError("temperature must be finite.")
            if not 0 <= self.temperature <= 2:
                raise ValueError("temperature must be between 0 and 2.")
        if self.max_new_tokens is not None:
            if isinstance(self.max_new_tokens, bool) or not isinstance(
                self.max_new_tokens, int
            ):
                raise TypeError("max_new_tokens must be an integer or None.")
            if not 1 <= self.max_new_tokens <= 2_147_483_647:
                raise ValueError(
                    "max_new_tokens must be between 1 and 2147483647."
                )


@dataclass(frozen=True, slots=True)
class GlossaryRequestProvenance:
    """Local-only glossary identity used by request records and cache keys."""

    glossary_id: str
    profile_id: str
    glossary_version: int
    normalization_version: str
    selection_fingerprint: str
    truncated: bool

    def __post_init__(self) -> None:
        for field_name in (
            "glossary_id",
            "profile_id",
            "normalization_version",
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str):
                raise TypeError(f"{field_name} must be a string.")
            if not value.strip():
                raise ValueError(f"{field_name} must not be empty.")
        if isinstance(self.glossary_version, bool) or not isinstance(
            self.glossary_version,
            int,
        ):
            raise TypeError("glossary_version must be an integer.")
        if self.glossary_version < 1:
            raise ValueError("glossary_version must be positive.")
        if not isinstance(self.selection_fingerprint, str):
            raise TypeError("selection_fingerprint must be a string.")
        if len(self.selection_fingerprint) != 64 or any(
            character not in "0123456789abcdef"
            for character in self.selection_fingerprint
        ):
            raise ValueError(
                "selection_fingerprint must be a lowercase SHA-256 hex digest."
            )
        if not isinstance(self.truncated, bool):
            raise TypeError("truncated must be a boolean.")


@dataclass(frozen=True, slots=True)
class ContextRequestProvenance:
    """Local-only context identity used by request records and future cache keys."""

    profile_id: str
    session_id: str
    policy_version: str
    context_hash: str
    selected_sentence_count: int
    estimated_tokens: int
    generation: int
    reset_reason: ContextResetReason | None = None

    def __post_init__(self) -> None:
        for field_name in ("profile_id", "session_id", "policy_version"):
            value = getattr(self, field_name)
            if not isinstance(value, str):
                raise TypeError(f"{field_name} must be a string.")
            if not value.strip():
                raise ValueError(f"{field_name} must not be empty.")
        if not isinstance(self.context_hash, str) or len(self.context_hash) != 64 or any(
            character not in "0123456789abcdef" for character in self.context_hash
        ):
            raise ValueError("context_hash must be a lowercase SHA-256 hex digest.")
        for field_name, maximum in (
            ("selected_sentence_count", 10),
            ("estimated_tokens", 1_200),
        ):
            value = getattr(self, field_name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{field_name} must be an integer.")
            if not 0 <= value <= maximum:
                raise ValueError(f"{field_name} must be between 0 and {maximum}.")
        if isinstance(self.generation, bool) or not isinstance(self.generation, int):
            raise TypeError("generation must be an integer.")
        if self.generation < 0:
            raise ValueError("generation must be non-negative.")
        if self.reset_reason is not None and not isinstance(
            self.reset_reason,
            ContextResetReason,
        ):
            raise TypeError("reset_reason must be ContextResetReason or None.")


@dataclass(frozen=True, slots=True)
class ChatCompletionRequest:
    correlation: TranslationCorrelation
    messages: tuple[ChatMessage, ...]
    json_schema: Mapping[str, object] | None = None
    repair_attempt: int = 0
    generation_options: ChatGenerationOptions | None = None
    glossary_provenance: GlossaryRequestProvenance | None = None
    context_provenance: ContextRequestProvenance | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(self.messages, tuple) or not self.messages:
            raise ValueError("messages must be a non-empty tuple.")
        if any(not isinstance(message, ChatMessage) for message in self.messages):
            raise TypeError("messages must contain ChatMessage values.")
        if self.json_schema is not None and not isinstance(self.json_schema, Mapping):
            raise TypeError("json_schema must be a mapping or None.")
        if isinstance(self.repair_attempt, bool) or not isinstance(
            self.repair_attempt, int
        ):
            raise TypeError("repair_attempt must be an integer.")
        if self.repair_attempt not in {0, 1}:
            raise ValueError("repair_attempt must be 0 or 1.")
        if self.generation_options is not None and not isinstance(
            self.generation_options, ChatGenerationOptions
        ):
            raise TypeError(
                "generation_options must be ChatGenerationOptions or None."
            )
        if self.glossary_provenance is not None and not isinstance(
            self.glossary_provenance,
            GlossaryRequestProvenance,
        ):
            raise TypeError(
                "glossary_provenance must be GlossaryRequestProvenance or None."
            )
        if self.context_provenance is not None and not isinstance(
            self.context_provenance,
            ContextRequestProvenance,
        ):
            raise TypeError(
                "context_provenance must be ContextRequestProvenance or None."
            )


class StreamingChatProvider(Protocol):
    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]: ...


class StructuredOutputCodec(Protocol):
    def stage1_json_schema(self) -> Mapping[str, object]: ...

    def stage2_json_schema(self) -> Mapping[str, object]: ...

    def parse_stage1(
        self,
        text: str,
        *,
        region_ids: tuple[str, ...],
    ) -> Stage1Result: ...

    def parse_stage2(self, text: str) -> Stage2Result: ...


class RepairRequestFactory(Protocol):
    def build(
        self,
        original: ChatCompletionRequest,
        *,
        invalid_output: str,
        validation_errors: tuple[str, ...],
    ) -> ChatCompletionRequest: ...


class TranslationPreviewSink(Protocol):
    def update(
        self,
        correlation: TranslationCorrelation,
        text: str,
        *,
        repair_attempt: int,
    ) -> None: ...

    def clear(self, correlation: TranslationCorrelation) -> None: ...


class TranslationOverlaySink(Protocol):
    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None: ...

class TranslationDatabaseSink(Protocol):
    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None: ...



class TranslationCommitSink(Protocol):
    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
        *,
        overlay_allowed: bool,
    ) -> TranslationCommitOutcome: ...


class TranslationExecutionGuard(Protocol):
    def is_cancelled(self, correlation: TranslationCorrelation) -> bool: ...

    def is_stage1_current(self, correlation: TranslationCorrelation) -> bool: ...

    def is_stage2_correlation_valid(
        self,
        correlation: TranslationCorrelation,
    ) -> bool: ...

    def is_overlay_current(self, correlation: TranslationCorrelation) -> bool: ...

    def commit_if_current(
        self,
        correlation: TranslationCorrelation,
        commit: Callable[[bool], TranslationCommitOutcome],
    ) -> GuardedCommitOutcome:
        """Check state and invoke commit while holding the scheduler state lock."""
        ...


__all__ = [
    "ChatCompletionRequest",
    "ChatGenerationOptions",
    "ChatMessage",
    "ChatRole",
    "ContextRequestProvenance",
    "GlossaryRequestProvenance",
    "GuardedCommitOutcome",
    "RepairRequestFactory",
    "StreamingChatProvider",
    "StructuredOutputCodec",
    "TranslationCommitOutcome",
    "TranslationCommitSink",
    "TranslationDatabaseSink",
    "TranslationExecutionGuard",
    "TranslationOverlaySink",
    "TranslationPreviewSink",
]
