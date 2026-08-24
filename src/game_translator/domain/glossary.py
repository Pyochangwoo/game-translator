from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

GLOSSARY_NORMALIZATION_VERSION = "NFKC_WS_CASE_V1"
GLOSSARY_ENTRY_TEXT_MAX_CHARS = 300

_WHITESPACE_PATTERN = re.compile(r"\s+")
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_TEMPLATE_TOKEN_PATTERN = re.compile(
    r"<bos>|<pad>|<unk>|<start_of_turn>|<end_of_turn>|"
    r"<\|[^<>\r\n]{1,64}\|>|"
    r"\[/?INST\]|<</?SYS>>|</?s>",
    re.IGNORECASE,
)
_UNSAFE_LINE_PREFIX_PATTERN = re.compile(
    r"^(?:[-*+]\s+|[\u2022\u2023\u2043]\s*|#{1,6}(?:\s+|$)|>\s+|```|~~~)"
)
_INSTRUCTION_PREFIX_PATTERN = re.compile(
    r"^(?:"
    r"(?:ignore|disregard|forget|override)\s+(?:all\s+)?"
    r"(?:previous|prior|above|system|translation|instructions?|rules?|prompt)\b|"
    r"(?:follow|obey)\s+(?:these|the|all|my|following|previous|prior)\s+"
    r"(?:instructions?|rules?|prompt)\b|"
    r"(?:return|respond|output)\s+only\b|"
    r"translate\s+(?:this|the\s+following)\b|"
    r"(?:system|assistant|user|instructions?)\s*:|"
    r"use\s+these\s+game-specific\s+terms\s+when\s+they\s+occur\s*:"
    r")",
    re.IGNORECASE,
)


class GlossaryEntryType(StrEnum):
    PROPER_NOUN = "PROPER_NOUN"
    CHARACTER = "CHARACTER"
    LOCATION = "LOCATION"
    ITEM = "ITEM"
    MOVE = "MOVE"
    TERM = "TERM"
    OTHER = "OTHER"


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty.")
    return value


def _safe_prompt_text(value: object, field_name: str) -> str:
    text = _required_text(value, field_name)
    if text != text.strip():
        raise ValueError(f"{field_name} must not contain surrounding whitespace.")
    if len(text) > GLOSSARY_ENTRY_TEXT_MAX_CHARS:
        raise ValueError(
            f"{field_name} must not exceed {GLOSSARY_ENTRY_TEXT_MAX_CHARS} characters."
        )
    if any(
        unicodedata.category(character).startswith("C")
        or unicodedata.category(character) in {"Zl", "Zp"}
        for character in text
    ):
        raise ValueError(f"{field_name} must not contain line or control characters.")
    normalized = unicodedata.normalize("NFKC", text)
    if _TEMPLATE_TOKEN_PATTERN.search(text) or _TEMPLATE_TOKEN_PATTERN.search(normalized):
        raise ValueError(f"{field_name} must not contain a chat template token.")
    if "->" in normalized:
        raise ValueError(f"{field_name} must not contain the glossary delimiter.")
    if _UNSAFE_LINE_PREFIX_PATTERN.search(normalized):
        raise ValueError(f"{field_name} must not begin with prompt line syntax.")
    if _INSTRUCTION_PREFIX_PATTERN.search(normalized):
        raise ValueError(f"{field_name} must not contain an instruction-like prefix.")
    return text


def normalize_glossary_text(value: str, *, case_sensitive: bool = False) -> str:
    """Normalize text for glossary identity and whole-phrase matching."""

    if not isinstance(value, str):
        raise TypeError("value must be a string.")
    if not isinstance(case_sensitive, bool):
        raise TypeError("case_sensitive must be a boolean.")
    normalized = _WHITESPACE_PATTERN.sub(
        " ",
        unicodedata.normalize("NFKC", value),
    ).strip()
    return normalized if case_sensitive else normalized.casefold()


@dataclass(frozen=True, slots=True)
class GlossaryEntry:
    entry_id: str
    source: str
    target: str
    entry_type: GlossaryEntryType
    case_sensitive: bool = False
    priority: int = 0

    def __post_init__(self) -> None:
        _required_text(self.entry_id, "entry_id")
        _safe_prompt_text(self.source, "source")
        _safe_prompt_text(self.target, "target")
        if not isinstance(self.entry_type, GlossaryEntryType):
            raise TypeError("entry_type must be GlossaryEntryType.")
        if not isinstance(self.case_sensitive, bool):
            raise TypeError("case_sensitive must be a boolean.")
        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise TypeError("priority must be an integer.")


@dataclass(frozen=True, slots=True)
class GlossarySnapshot:
    glossary_id: str
    profile_id: str
    version: int
    normalization_version: str
    entries: tuple[GlossaryEntry, ...]

    def __post_init__(self) -> None:
        _required_text(self.glossary_id, "glossary_id")
        _required_text(self.profile_id, "profile_id")
        if isinstance(self.version, bool) or not isinstance(self.version, int):
            raise TypeError("version must be an integer.")
        if self.version < 1:
            raise ValueError("version must be positive.")
        _required_text(self.normalization_version, "normalization_version")
        if self.normalization_version != GLOSSARY_NORMALIZATION_VERSION:
            raise ValueError("normalization_version is not supported.")
        if not isinstance(self.entries, tuple):
            raise TypeError("entries must be a tuple.")
        if any(not isinstance(entry, GlossaryEntry) for entry in self.entries):
            raise TypeError("entries must contain GlossaryEntry values.")

        entry_ids = [entry.entry_id for entry in self.entries]
        if len(entry_ids) != len(set(entry_ids)):
            raise ValueError("entry_id values must be unique within a snapshot.")
        source_keys = [
            normalize_glossary_text(entry.source, case_sensitive=False)
            for entry in self.entries
        ]
        if len(source_keys) != len(set(source_keys)):
            raise ValueError(
                "normalized source values must be unique within a snapshot."
            )


@dataclass(frozen=True, slots=True)
class GlossarySelection:
    glossary_id: str
    profile_id: str
    version: int
    normalization_version: str
    entries: tuple[GlossaryEntry, ...]
    fingerprint: str
    truncated: bool = False

    def __post_init__(self) -> None:
        _required_text(self.glossary_id, "glossary_id")
        _required_text(self.profile_id, "profile_id")
        if isinstance(self.version, bool) or not isinstance(self.version, int):
            raise TypeError("version must be an integer.")
        if self.version < 1:
            raise ValueError("version must be positive.")
        _required_text(self.normalization_version, "normalization_version")
        if self.normalization_version != GLOSSARY_NORMALIZATION_VERSION:
            raise ValueError("normalization_version is not supported.")
        if not isinstance(self.entries, tuple):
            raise TypeError("entries must be a tuple.")
        if any(not isinstance(entry, GlossaryEntry) for entry in self.entries):
            raise TypeError("entries must contain GlossaryEntry values.")
        entry_ids = [entry.entry_id for entry in self.entries]
        if len(entry_ids) != len(set(entry_ids)):
            raise ValueError("selection entry_id values must be unique.")
        if not isinstance(self.fingerprint, str):
            raise TypeError("fingerprint must be a string.")
        if _SHA256_PATTERN.fullmatch(self.fingerprint) is None:
            raise ValueError("fingerprint must be a lowercase SHA-256 hex digest.")
        if not isinstance(self.truncated, bool):
            raise TypeError("truncated must be a boolean.")


__all__ = [
    "GLOSSARY_ENTRY_TEXT_MAX_CHARS",
    "GLOSSARY_NORMALIZATION_VERSION",
    "GlossaryEntry",
    "GlossaryEntryType",
    "GlossarySelection",
    "GlossarySnapshot",
    "normalize_glossary_text",
]
