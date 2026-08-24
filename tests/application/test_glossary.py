from __future__ import annotations

import hashlib
import json

from game_translator.application import (
    GLOSSARY_MAX_BLOCK_CHARS,
    GLOSSARY_MAX_SELECTED_ENTRIES,
    GLOSSARY_SYSTEM_HEADER,
    render_glossary_block,
    select_glossary_matches,
)
from game_translator.domain import (
    GLOSSARY_NORMALIZATION_VERSION,
    GlossaryEntry,
    GlossaryEntryType,
    GlossarySnapshot,
)


def _entry(
    entry_id: str,
    source: str,
    target: str,
    *,
    case_sensitive: bool = False,
    priority: int = 0,
) -> GlossaryEntry:
    return GlossaryEntry(
        entry_id,
        source,
        target,
        GlossaryEntryType.TERM,
        case_sensitive,
        priority,
    )


def _snapshot(
    *entries: GlossaryEntry,
    version: int = 1,
    glossary_id: str = "glossary-1",
    profile_id: str = "profile-1",
) -> GlossarySnapshot:
    return GlossarySnapshot(
        glossary_id,
        profile_id,
        version,
        GLOSSARY_NORMALIZATION_VERSION,
        entries,
    )


def test_selector_uses_nfkc_casefold_whitespace_and_whole_phrase_boundaries() -> None:
    snapshot = _snapshot(
        _entry("cat", "cat", "고양이"),
        _entry("mara", "Mara", "마라"),
        _entry(
            "potion",
            "\uff33\uff55\uff50\uff45\uff52   Potion",
            "고급 상처약",
        ),
        _entry("street", "Straße", "거리"),
    )

    selection = select_glossary_matches(
        "Caterpie met MARA's  SUPER Potion on STRASSE.",
        snapshot,
    )

    assert [entry.entry_id for entry in selection.entries] == [
        "mara",
        "potion",
        "street",
    ]
    assert selection.truncated is False
    assert "cat -> 고양이" not in render_glossary_block(selection)


def test_selector_requires_complete_unicode_character_and_mark_boundaries() -> None:
    selection = select_glossary_matches(
        "İ a\u0338",
        _snapshot(
            _entry("ascii-i", "i", "아이"),
            _entry("plain-a", "a", "에이"),
        ),
    )
    complete_characters = select_glossary_matches(
        "İ a\u0338",
        _snapshot(
            _entry("dotted-i", "i\u0307", "점 있는 아이"),
            _entry("overlay-a", "a\u0338", "겹친 에이"),
        ),
    )

    assert selection.entries == ()
    assert [entry.entry_id for entry in complete_characters.entries] == [
        "dotted-i",
        "overlay-a",
    ]


def test_case_sensitive_entry_matches_only_the_preserved_case() -> None:
    selection = select_glossary_matches(
        "may meet May before MAY leaves.",
        _snapshot(
            _entry(
                "may-character",
                "May",
                "메이",
                case_sensitive=True,
            )
        ),
    )

    assert [entry.entry_id for entry in selection.entries] == ["may-character"]


def test_overlap_precedence_is_longest_then_priority_then_stable_id() -> None:
    longest = select_glossary_matches(
        "Use a Super Potion.",
        _snapshot(
            _entry("potion", "Potion", "상처약", priority=999),
            _entry("super", "Super Potion", "고급 상처약"),
        ),
    )
    priority = select_glossary_matches(
        "alpha beta gamma",
        _snapshot(
            _entry("left", "alpha beta", "왼쪽"),
            _entry("right", "beta gamma", "오른쪽", priority=1),
        ),
    )
    stable_id = select_glossary_matches(
        "alpha beta gamma",
        _snapshot(
            _entry("z-entry", "alpha beta", "왼쪽"),
            _entry("a-entry", "beta gamma", "오른쪽"),
        ),
    )

    assert [entry.entry_id for entry in longest.entries] == ["super"]
    assert [entry.entry_id for entry in priority.entries] == ["right"]
    assert [entry.entry_id for entry in stable_id.entries] == ["a-entry"]


def test_selected_entries_render_in_first_occurrence_order() -> None:
    snapshot = _snapshot(
        _entry("second", "Second", "둘째"),
        _entry("first", "First", "첫째"),
    )

    selection = select_glossary_matches("First, then Second.", snapshot)

    assert [entry.entry_id for entry in selection.entries] == ["first", "second"]
    assert render_glossary_block(selection) == (
        f"{GLOSSARY_SYSTEM_HEADER}\n- First -> 첫째\n- Second -> 둘째"
    )


def test_selector_enforces_entry_and_block_limits_and_marks_truncation() -> None:
    entries = tuple(
        _entry(f"term-{index}", f"Term{index}", f"용어{index}")
        for index in range(GLOSSARY_MAX_SELECTED_ENTRIES + 1)
    )
    source = " ".join(entry.source for entry in entries)

    entry_limited = select_glossary_matches(source, _snapshot(*entries))
    first = _entry("first", "First", "가" * 30)
    second = _entry("second", "Second", "나" * 30)
    one_entry_block_length = len(
        f"{GLOSSARY_SYSTEM_HEADER}\n- {first.source} -> {first.target}"
    )
    block_limited = select_glossary_matches(
        "First Second",
        _snapshot(first, second),
        max_block_chars=one_entry_block_length,
    )

    assert len(entry_limited.entries) == GLOSSARY_MAX_SELECTED_ENTRIES
    assert entry_limited.truncated is True
    assert len(render_glossary_block(entry_limited)) <= GLOSSARY_MAX_BLOCK_CHARS
    assert [entry.entry_id for entry in block_limited.entries] == ["first"]
    assert block_limited.truncated is True


def test_fingerprint_is_stable_and_includes_snapshot_version() -> None:
    first = _entry("first", "First", "첫째")
    second = _entry("second", "Second", "둘째")

    ordered = select_glossary_matches(
        "First Second",
        _snapshot(first, second, version=1),
    )
    reversed_snapshot = select_glossary_matches(
        "First Second",
        _snapshot(second, first, version=1),
    )
    newer = select_glossary_matches(
        "First Second",
        _snapshot(first, second, version=2),
    )
    other_glossary = select_glossary_matches(
        "First Second",
        _snapshot(first, second, glossary_id="glossary-2"),
    )
    other_profile = select_glossary_matches(
        "First Second",
        _snapshot(first, second, profile_id="profile-2"),
    )
    canonical = {
        "entries": [
            {
                "case_sensitive": entry.case_sensitive,
                "entry_id": entry.entry_id,
                "entry_type": entry.entry_type.value,
                "priority": entry.priority,
                "source": entry.source,
                "target": entry.target,
            }
            for entry in ordered.entries
        ],
        "glossary_id": "glossary-1",
        "normalization_version": GLOSSARY_NORMALIZATION_VERSION,
        "profile_id": "profile-1",
        "snapshot_version": 1,
    }
    expected = hashlib.sha256(
        json.dumps(
            canonical,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    assert ordered.fingerprint == reversed_snapshot.fingerprint
    assert ordered.fingerprint != newer.fingerprint
    assert ordered.fingerprint != other_glossary.fingerprint
    assert ordered.fingerprint != other_profile.fingerprint
    assert ordered.fingerprint == expected
    assert len(ordered.fingerprint) == 64
    assert ordered.glossary_id == "glossary-1"
    assert ordered.profile_id == "profile-1"
    assert ordered.version == 1
    assert ordered.normalization_version == GLOSSARY_NORMALIZATION_VERSION
