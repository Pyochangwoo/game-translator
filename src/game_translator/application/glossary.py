from __future__ import annotations

import hashlib
import json
import unicodedata
from dataclasses import dataclass

from game_translator.domain.glossary import (
    GlossaryEntry,
    GlossarySelection,
    GlossarySnapshot,
    normalize_glossary_text,
)

GLOSSARY_MAX_SELECTED_ENTRIES = 8
GLOSSARY_MAX_BLOCK_CHARS = 1024
GLOSSARY_SYSTEM_HEADER = "Use these game-specific terms when they occur:"


@dataclass(frozen=True, slots=True)
class _MatchCandidate:
    entry: GlossaryEntry
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start


def _casefold_with_positions(value: str) -> tuple[str, tuple[int, ...]]:
    folded: list[str] = []
    original_positions: list[int] = []
    for index, character in enumerate(value):
        folded_character = character.casefold()
        folded.append(folded_character)
        original_positions.extend(index for _ in folded_character)
    return "".join(folded), tuple(original_positions)


def _is_word_character(value: str) -> bool:
    return (
        value == "_"
        or value.isalnum()
        or unicodedata.category(value).startswith("M")
    )


def _is_original_character_span(
    start: int,
    end: int,
    original_positions: tuple[int, ...],
) -> bool:
    starts_at_character = (
        start == 0 or original_positions[start - 1] != original_positions[start]
    )
    ends_at_character = (
        end == len(original_positions)
        or original_positions[end - 1] != original_positions[end]
    )
    return starts_at_character and ends_at_character


def _whole_phrase_spans(value: str, phrase: str) -> tuple[tuple[int, int], ...]:
    spans: list[tuple[int, int]] = []
    search_from = 0
    while True:
        start = value.find(phrase, search_from)
        if start < 0:
            return tuple(spans)
        end = start + len(phrase)
        left_boundary = start == 0 or not _is_word_character(value[start - 1])
        right_boundary = end == len(value) or not _is_word_character(value[end])
        if left_boundary and right_boundary:
            spans.append((start, end))
        search_from = start + 1


def _entry_candidates(
    normalized_source: str,
    folded_source: str,
    original_positions: tuple[int, ...],
    entry: GlossaryEntry,
) -> tuple[_MatchCandidate, ...]:
    normalized_term = normalize_glossary_text(
        entry.source,
        case_sensitive=entry.case_sensitive,
    )
    if entry.case_sensitive:
        return tuple(
            _MatchCandidate(entry, start, end)
            for start, end in _whole_phrase_spans(
                normalized_source,
                normalized_term,
            )
        )

    matches: list[_MatchCandidate] = []
    for folded_start, folded_end in _whole_phrase_spans(
        folded_source,
        normalized_term,
    ):
        if not _is_original_character_span(
            folded_start,
            folded_end,
            original_positions,
        ):
            continue
        start = original_positions[folded_start]
        end = original_positions[folded_end - 1] + 1
        matches.append(_MatchCandidate(entry, start, end))
    return tuple(matches)


def _overlaps(
    candidate: _MatchCandidate,
    accepted: _MatchCandidate,
) -> bool:
    return candidate.start < accepted.end and accepted.start < candidate.end


def _non_overlapping_entries(
    normalized_source: str,
    snapshot: GlossarySnapshot,
) -> tuple[GlossaryEntry, ...]:
    folded_source, original_positions = _casefold_with_positions(normalized_source)
    candidates = [
        candidate
        for entry in snapshot.entries
        for candidate in _entry_candidates(
            normalized_source,
            folded_source,
            original_positions,
            entry,
        )
    ]
    candidates.sort(
        key=lambda candidate: (
            -candidate.length,
            -candidate.entry.priority,
            candidate.entry.entry_id,
            candidate.start,
            candidate.end,
        )
    )

    accepted: list[_MatchCandidate] = []
    for candidate in candidates:
        if any(_overlaps(candidate, other) for other in accepted):
            continue
        accepted.append(candidate)

    first_occurrence: dict[str, _MatchCandidate] = {}
    for candidate in accepted:
        current = first_occurrence.get(candidate.entry.entry_id)
        if current is None or candidate.start < current.start:
            first_occurrence[candidate.entry.entry_id] = candidate
    ordered = sorted(
        first_occurrence.values(),
        key=lambda candidate: (candidate.start, candidate.entry.entry_id),
    )
    return tuple(candidate.entry for candidate in ordered)


def _render_entries(entries: tuple[GlossaryEntry, ...]) -> str:
    if not entries:
        return ""
    lines = "\n".join(f"- {entry.source} -> {entry.target}" for entry in entries)
    return f"{GLOSSARY_SYSTEM_HEADER}\n{lines}"


def render_glossary_block(selection: GlossarySelection) -> str:
    """Render only selected source/target pairs for the Rosetta system suffix."""

    if not isinstance(selection, GlossarySelection):
        raise TypeError("selection must be GlossarySelection.")
    if len(selection.entries) > GLOSSARY_MAX_SELECTED_ENTRIES:
        raise ValueError("selection exceeds the glossary entry limit.")
    block = _render_entries(selection.entries)
    if len(block) > GLOSSARY_MAX_BLOCK_CHARS:
        raise ValueError("selection exceeds the glossary block character limit.")
    return block


def _fingerprint(
    snapshot: GlossarySnapshot,
    entries: tuple[GlossaryEntry, ...],
) -> str:
    canonical = {
        "entries": [
            {
                "entry_id": entry.entry_id,
                "source": entry.source,
                "target": entry.target,
                "entry_type": entry.entry_type.value,
                "case_sensitive": entry.case_sensitive,
                "priority": entry.priority,
            }
            for entry in entries
        ],
        "glossary_id": snapshot.glossary_id,
        "normalization_version": snapshot.normalization_version,
        "profile_id": snapshot.profile_id,
        "snapshot_version": snapshot.version,
    }
    payload = json.dumps(
        canonical,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _positive_limit(value: object, field_name: str, upper_bound: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer.")
    if not 1 <= value <= upper_bound:
        raise ValueError(f"{field_name} must be between 1 and {upper_bound}.")
    return value


def select_glossary_matches(
    source_text: str,
    snapshot: GlossarySnapshot,
    *,
    max_entries: int = GLOSSARY_MAX_SELECTED_ENTRIES,
    max_block_chars: int = GLOSSARY_MAX_BLOCK_CHARS,
) -> GlossarySelection:
    """Select deterministic, non-overlapping whole-phrase matches for one source."""

    if not isinstance(source_text, str):
        raise TypeError("source_text must be a string.")
    if not isinstance(snapshot, GlossarySnapshot):
        raise TypeError("snapshot must be GlossarySnapshot.")
    entry_limit = _positive_limit(
        max_entries,
        "max_entries",
        GLOSSARY_MAX_SELECTED_ENTRIES,
    )
    block_limit = _positive_limit(
        max_block_chars,
        "max_block_chars",
        GLOSSARY_MAX_BLOCK_CHARS,
    )
    normalized_source = normalize_glossary_text(source_text, case_sensitive=True)
    candidates = _non_overlapping_entries(normalized_source, snapshot)

    selected: list[GlossaryEntry] = []
    truncated = False
    for entry in candidates:
        if len(selected) >= entry_limit:
            truncated = True
            continue
        tentative = (*selected, entry)
        if len(_render_entries(tentative)) > block_limit:
            truncated = True
            continue
        selected.append(entry)

    selected_entries = tuple(selected)
    return GlossarySelection(
        glossary_id=snapshot.glossary_id,
        profile_id=snapshot.profile_id,
        version=snapshot.version,
        normalization_version=snapshot.normalization_version,
        entries=selected_entries,
        fingerprint=_fingerprint(snapshot, selected_entries),
        truncated=truncated,
    )


__all__ = [
    "GLOSSARY_MAX_BLOCK_CHARS",
    "GLOSSARY_MAX_SELECTED_ENTRIES",
    "GLOSSARY_SYSTEM_HEADER",
    "render_glossary_block",
    "select_glossary_matches",
]
