from __future__ import annotations

from dataclasses import replace

import pytest

from game_translator.domain.context import (
    ContextSelection,
    ContextSentence,
    ContextSettings,
    normalize_context_text,
)
from game_translator.domain.models import RegionType


def _sentence(**changes: object) -> ContextSentence:
    values: dict[str, object] = {
        "profile_id": "profile-1",
        "session_id": "session-1",
        "capture_group_id": "capture-1",
        "region_id": "region-1",
        "sentence_id": "sentence-1",
        "region_type": RegionType.DIALOGUE,
        "source_text": "Wait by the north gate.",
        "translation": "북쪽 문 옆에서 기다려.",
        "observed_at_ns": 1,
    }
    values.update(changes)
    return ContextSentence(**values)  # type: ignore[arg-type]


def test_context_settings_defaults_and_frozen_bounds() -> None:
    settings = ContextSettings()

    assert settings == ContextSettings(
        enabled=True,
        previous_sentence_count=3,
        token_budget=700,
        include_previous_translation=False,
        inactivity_reset_minutes=0,
    )
    for changes, message in (
        ({"previous_sentence_count": 11}, "previous_sentence_count"),
        ({"token_budget": 1_201}, "token_budget"),
        ({"inactivity_reset_minutes": -1}, "inactivity_reset_minutes"),
    ):
        with pytest.raises(ValueError, match=message):
            replace(settings, **changes)


def test_context_sentence_normalizes_ocr_text_without_exposing_text_in_repr() -> None:
    sentence = _sentence(source_text="  WAIT\n by  the north gate.  ")

    assert sentence.normalized_source == "wait by the north gate."
    assert normalize_context_text("\uff21  B") == "a b"
    representation = repr(sentence)
    assert sentence.source_text not in representation
    assert sentence.translation not in representation


def test_context_selection_rejects_cross_scope_entries() -> None:
    with pytest.raises(ValueError, match="profile and session"):
        ContextSelection(
            profile_id="profile-2",
            session_id="session-1",
            entries=(_sentence(),),
            context_hash="a" * 64,
            estimated_tokens=1,
            generation=0,
        )
