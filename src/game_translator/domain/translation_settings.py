from __future__ import annotations

import hashlib
import ipaddress
import math
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from urllib.parse import urlsplit
from uuid import UUID

from game_translator.domain.glossary import (
    GLOSSARY_NORMALIZATION_VERSION,
    GlossaryEntry,
    GlossaryEntryType,
    GlossarySnapshot,
    normalize_glossary_text,
)

AI_PROFILE_NAME_MAX_CHARS = 200
AI_MODEL_MAX_CHARS = 256
PROMPT_MAX_CHARS = 4_000
GLOSSARY_NOTES_MAX_CHARS = 1_000
BUNDLED_LOCAL_CHAT_COMPLETIONS_URL = (
    "http://127.0.0.1:18080/v1/chat/completions"
)
BUNDLED_LOCAL_MODEL_ALIAS = "game-translator-rosetta-4b"


class AiProviderKind(StrEnum):
    LOCAL_BUNDLED = "LOCAL_BUNDLED"
    OPENAI_COMPATIBLE = "OPENAI_COMPATIBLE"


class TokenLimitField(StrEnum):
    MAX_COMPLETION_TOKENS = "max_completion_tokens"
    MAX_TOKENS = "max_tokens"


class GlossaryReviewStatus(StrEnum):
    APPROVED = "APPROVED"
    PENDING = "PENDING"


class GlossaryDistributionScope(StrEnum):
    LOCAL_ONLY = "LOCAL_ONLY"
    REDISTRIBUTABLE = "REDISTRIBUTABLE"


def _canonical_uuid(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError(f"{field_name} must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError(f"{field_name} must be a non-nil canonical UUID.")
    return value


def _utc_datetime(value: object, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime.")
    if value.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name} must be timezone-aware UTC.")
    return value.astimezone(UTC)


def _single_line(value: object, field_name: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value or value != value.strip() or len(value) > maximum:
        raise ValueError(
            f"{field_name} must be non-empty without surrounding whitespace and "
            f"at most {maximum} characters."
        )
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError(f"{field_name} must not contain control characters.")
    return value


def _optional_prompt(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if len(value) > PROMPT_MAX_CHARS:
        raise ValueError(f"{field_name} must not exceed {PROMPT_MAX_CHARS} characters.")
    if value and value != value.strip():
        raise ValueError(f"{field_name} must not have surrounding whitespace.")
    for character in value:
        category = unicodedata.category(character)
        if category.startswith("C") and character not in {"\n", "\t"}:
            raise ValueError(f"{field_name} must not contain control characters.")
    normalized = unicodedata.normalize("NFKC", value).casefold()
    forbidden = (
        "<start_of_turn>",
        "<end_of_turn>",
        "<|system|>",
        "<|user|>",
        "<|assistant|>",
        "[inst]",
        "[/inst]",
    )
    if any(token in normalized for token in forbidden):
        raise ValueError(f"{field_name} must not contain provider template tokens.")
    return value


@dataclass(frozen=True, slots=True)
class AiProviderProfile:
    id: str
    name: str
    provider: AiProviderKind
    base_url: str
    model: str
    timeout_ms: int
    max_new_tokens: int
    temperature: float
    token_limit_field: TokenLimitField
    credential_id: str
    enabled: bool

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        _single_line(self.name, "name", AI_PROFILE_NAME_MAX_CHARS)
        if not isinstance(self.provider, AiProviderKind):
            raise TypeError("provider must be AiProviderKind.")
        _single_line(self.base_url, "base_url", 2_048)
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or not parsed.path
            or parsed.path == "/"
        ):
            raise ValueError("base_url must be an absolute HTTP(S) endpoint URL.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("base_url must not contain credentials, query, or fragment.")
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("base_url contains an invalid port.") from None
        if port is not None and not 1 <= port <= 65_535:
            raise ValueError("base_url contains an invalid port.")
        hostname = parsed.hostname
        if hostname is None:
            raise ValueError("base_url must include a hostname.")
        if parsed.scheme == "http":
            try:
                is_loopback = ipaddress.ip_address(hostname).is_loopback
            except ValueError:
                is_loopback = hostname.casefold() == "localhost"
            if not is_loopback:
                raise ValueError("plain HTTP base_url is allowed only for loopback hosts.")
        _single_line(self.model, "model", AI_MODEL_MAX_CHARS)
        if self.provider is AiProviderKind.LOCAL_BUNDLED and (
            self.base_url != BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
            or self.model != BUNDLED_LOCAL_MODEL_ALIAS
        ):
            raise ValueError(
                "LOCAL_BUNDLED requires the fixed local endpoint and model alias."
            )
        if isinstance(self.timeout_ms, bool) or not isinstance(self.timeout_ms, int):
            raise TypeError("timeout_ms must be an integer.")
        if not 100 <= self.timeout_ms <= 600_000:
            raise ValueError("timeout_ms must be between 100 and 600000.")
        if isinstance(self.max_new_tokens, bool) or not isinstance(
            self.max_new_tokens, int
        ):
            raise TypeError("max_new_tokens must be an integer.")
        if not 1 <= self.max_new_tokens <= 8_192:
            raise ValueError("max_new_tokens must be between 1 and 8192.")
        if isinstance(self.temperature, bool) or not isinstance(
            self.temperature, (int, float)
        ):
            raise TypeError("temperature must be a number.")
        if not math.isfinite(self.temperature) or not 0 <= self.temperature <= 2:
            raise ValueError("temperature must be finite and between 0 and 2.")
        if not isinstance(self.token_limit_field, TokenLimitField):
            raise TypeError("token_limit_field must be TokenLimitField.")
        _single_line(self.credential_id, "credential_id", 256)
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")


@dataclass(frozen=True, slots=True)
class PromptProfile:
    id: str
    name: str
    version: int
    stage1_custom_prompt: str = ""
    stage2_custom_prompt: str = ""

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        _single_line(self.name, "name", AI_PROFILE_NAME_MAX_CHARS)
        if isinstance(self.version, bool) or not isinstance(self.version, int):
            raise TypeError("version must be an integer.")
        if self.version < 1:
            raise ValueError("version must be positive.")
        _optional_prompt(self.stage1_custom_prompt, "stage1_custom_prompt")
        _optional_prompt(self.stage2_custom_prompt, "stage2_custom_prompt")

    @property
    def fingerprint(self) -> str:
        payload = (
            f"prompt-v1\0{self.version}\0{self.stage1_custom_prompt}\0"
            f"{self.stage2_custom_prompt}"
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class GlossaryRecordEntry:
    entry: GlossaryEntry
    enabled: bool = True
    notes: str = ""
    review_status: GlossaryReviewStatus = GlossaryReviewStatus.APPROVED
    distribution_scope: GlossaryDistributionScope = (
        GlossaryDistributionScope.LOCAL_ONLY
    )

    def __post_init__(self) -> None:
        if not isinstance(self.entry, GlossaryEntry):
            raise TypeError("entry must be GlossaryEntry.")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")
        if not isinstance(self.notes, str) or len(self.notes) > GLOSSARY_NOTES_MAX_CHARS:
            raise ValueError(
                f"notes must be text no longer than {GLOSSARY_NOTES_MAX_CHARS} characters."
            )
        if any(
            unicodedata.category(character).startswith("C") and character != "\t"
            for character in self.notes
        ):
            raise ValueError("notes must not contain line or control characters.")
        if not isinstance(self.review_status, GlossaryReviewStatus):
            raise TypeError("review_status must be GlossaryReviewStatus.")
        if not isinstance(self.distribution_scope, GlossaryDistributionScope):
            raise TypeError("distribution_scope must be GlossaryDistributionScope.")
        if self.review_status is GlossaryReviewStatus.PENDING and self.enabled:
            raise ValueError("pending glossary entries must be disabled.")


@dataclass(frozen=True, slots=True)
class GlossaryDocument:
    id: str
    profile_id: str
    name: str
    version: int
    normalization_version: str
    entries: tuple[GlossaryRecordEntry, ...]

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        _canonical_uuid(self.profile_id, "profile_id")
        _single_line(self.name, "name", AI_PROFILE_NAME_MAX_CHARS)
        if isinstance(self.version, bool) or not isinstance(self.version, int):
            raise TypeError("version must be an integer.")
        if self.version < 1:
            raise ValueError("version must be positive.")
        if self.normalization_version != GLOSSARY_NORMALIZATION_VERSION:
            raise ValueError("normalization_version is not supported.")
        if not isinstance(self.entries, tuple) or any(
            not isinstance(entry, GlossaryRecordEntry) for entry in self.entries
        ):
            raise TypeError("entries must contain GlossaryRecordEntry values.")
        ids = [record.entry.entry_id for record in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("glossary entry IDs must be unique.")
        keys = [
            normalize_glossary_text(record.entry.source, case_sensitive=False)
            for record in self.entries
        ]
        if len(keys) != len(set(keys)):
            raise ValueError("normalized glossary sources must be unique.")

    def snapshot(self) -> GlossarySnapshot:
        return GlossarySnapshot(
            glossary_id=self.id,
            profile_id=self.profile_id,
            version=self.version,
            normalization_version=self.normalization_version,
            entries=tuple(
                record.entry
                for record in self.entries
                if record.enabled
                and record.review_status is GlossaryReviewStatus.APPROVED
            ),
        )


@dataclass(frozen=True, slots=True)
class ProfileTranslationSettings:
    profile_id: str
    fast_ai: AiProviderProfile
    detail_ai: AiProviderProfile
    prompt: PromptProfile
    glossary: GlossaryDocument
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        _canonical_uuid(self.profile_id, "profile_id")
        if not isinstance(self.fast_ai, AiProviderProfile):
            raise TypeError("fast_ai must be AiProviderProfile.")
        if not isinstance(self.detail_ai, AiProviderProfile):
            raise TypeError("detail_ai must be AiProviderProfile.")
        if not isinstance(self.prompt, PromptProfile):
            raise TypeError("prompt must be PromptProfile.")
        if not isinstance(self.glossary, GlossaryDocument):
            raise TypeError("glossary must be GlossaryDocument.")
        if self.glossary.profile_id != self.profile_id:
            raise ValueError("glossary must belong to the settings Profile.")
        created_at = _utc_datetime(self.created_at, "created_at")
        updated_at = _utc_datetime(self.updated_at, "updated_at")
        if updated_at < created_at:
            raise ValueError("updated_at must not precede created_at.")
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "updated_at", updated_at)


def new_glossary_record_entry(
    *,
    entry_id: str,
    source: str,
    target: str,
    entry_type: GlossaryEntryType,
    case_sensitive: bool = False,
    priority: int = 0,
    enabled: bool = True,
    notes: str = "",
    review_status: GlossaryReviewStatus = GlossaryReviewStatus.APPROVED,
    distribution_scope: GlossaryDistributionScope = (
        GlossaryDistributionScope.LOCAL_ONLY
    ),
) -> GlossaryRecordEntry:
    return GlossaryRecordEntry(
        GlossaryEntry(
            entry_id,
            source,
            target,
            entry_type,
            case_sensitive,
            priority,
        ),
        enabled,
        notes,
        review_status,
        distribution_scope,
    )


__all__ = [
    "BUNDLED_LOCAL_CHAT_COMPLETIONS_URL",
    "BUNDLED_LOCAL_MODEL_ALIAS",
    "AiProviderKind",
    "AiProviderProfile",
    "GlossaryDistributionScope",
    "GlossaryDocument",
    "GlossaryRecordEntry",
    "GlossaryReviewStatus",
    "ProfileTranslationSettings",
    "PromptProfile",
    "TokenLimitField",
    "new_glossary_record_entry",
]
