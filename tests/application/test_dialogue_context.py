from __future__ import annotations

import json
from pathlib import Path

import pytest

from game_translator.application.context import DialogueContextBuffer
from game_translator.application.use_cases.translate_plain import (
    PLAIN_TRANSLATION_SYSTEM_MESSAGE,
    build_plain_translation_request,
)
from game_translator.domain.context import (
    ContextRecordOutcome,
    ContextResetReason,
    ContextSentence,
    ContextSettings,
)
from game_translator.domain.models import RegionType
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)

_FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "context_cases.json"
_CONTEXT_CASES = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))["cases"]


def _sentence(
    sentence_id: str,
    source: str,
    *,
    profile_id: str = "profile-1",
    session_id: str = "session-1",
    observed_at_ns: int = 0,
    estimated_context_tokens: int | None = None,
    region_type: RegionType = RegionType.DIALOGUE,
    enabled: bool = True,
    context_enabled: bool = True,
) -> ContextSentence:
    return ContextSentence(
        profile_id=profile_id,
        session_id=session_id,
        capture_group_id=f"capture-{sentence_id}",
        region_id="dialogue-main",
        sentence_id=sentence_id,
        region_type=region_type,
        source_text=source,
        translation=f"번역 {sentence_id}",
        observed_at_ns=observed_at_ns,
        estimated_context_tokens=estimated_context_tokens,
        region_enabled=enabled,
        context_enabled=context_enabled,
    )


def _correlation(*, session_id: str = "session-private") -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id="request-private",
        capture_group_id="capture-private",
        session_id=session_id,
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("region-private", "sentence-private"),),
    )


@pytest.mark.parametrize(
    "case",
    _CONTEXT_CASES,
    ids=[case["case_id"] for case in _CONTEXT_CASES],
)
def test_context_buffer_matches_frozen_context_fixture(case: dict[str, object]) -> None:
    profile_id = f"profile-{case['case_id']}"
    buffer = DialogueContextBuffer()
    previous = case["previous"]
    assert isinstance(previous, list)
    last_observed_ns = 0
    for index, item in enumerate(previous, start=1):
        assert isinstance(item, dict)
        last_observed_ns = index * 1_000_000_000
        buffer.record(
            ContextSentence(
                profile_id=profile_id,
                session_id=str(item["session_id"]),
                capture_group_id=str(item.get("capture_group_id", f"capture-{index}")),
                region_id=str(item["region_id"]),
                sentence_id=str(item["sentence_id"]),
                region_type=RegionType(str(item["region_type"])),
                source_text=str(item["source"]),
                translation=str(item["translation"]),
                observed_at_ns=last_observed_ns,
                estimated_context_tokens=item.get("estimated_context_tokens"),
                region_enabled=bool(item["enabled"]),
                context_enabled=True,
            )
        )

    current = case["current"]
    policy = case["context_policy"]
    events = case["events"]
    assert isinstance(current, dict)
    assert isinstance(policy, dict)
    assert isinstance(events, list)
    current_session_id = str(current["session_id"])
    now_ns = last_observed_ns + 1
    expected_reset_reason: ContextResetReason | None = None
    for event in events:
        assert isinstance(event, dict)
        event_type = event["event_type"]
        if event_type == "MANUAL_CONTEXT_RESET":
            buffer.reset(profile_id, current_session_id, now_ns=now_ns)
            expected_reset_reason = ContextResetReason.MANUAL
            now_ns += 1
        elif event_type == "SESSION_CHANGED":
            expected_reset_reason = ContextResetReason.SESSION_CHANGED
        elif event_type == "INACTIVITY_TIMEOUT":
            expected_reset_reason = ContextResetReason.INACTIVITY_TIMEOUT

    threshold_seconds = policy.get("inactivity_reset_seconds")
    inactivity_minutes = 0
    if threshold_seconds is not None:
        inactivity_minutes = int(threshold_seconds) // 60
        elapsed_seconds = int(case["elapsed_seconds_since_previous"])
        now_ns = last_observed_ns + elapsed_seconds * 1_000_000_000

    region_type = RegionType(str(current["region_type"]))
    selection = buffer.select(
        profile_id,
        current_session_id,
        current_region_type=region_type,
        context_enabled=region_type in {RegionType.DIALOGUE, RegionType.CHOICE},
        settings=ContextSettings(
            previous_sentence_count=int(policy["history_limit"]),
            token_budget=int(policy["token_budget"]),
            inactivity_reset_minutes=inactivity_minutes,
        ),
        now_ns=now_ns,
    )

    assert [entry.sentence_id for entry in selection.entries] == case[
        "expected_context_sentence_ids"
    ]
    assert selection.reset_reason is expected_reset_reason


def test_buffer_deduplicates_and_selects_newest_entries_within_budget() -> None:
    buffer = DialogueContextBuffer()
    assert buffer.record(_sentence("first", "Wait here.", observed_at_ns=1)) is (
        ContextRecordOutcome.ADDED
    )
    assert buffer.record(
        _sentence("duplicate", "  WAIT\n here. ", observed_at_ns=2)
    ) is ContextRecordOutcome.DUPLICATE
    buffer.record(
        _sentence(
            "latest",
            "The courier has arrived.",
            observed_at_ns=3,
            estimated_context_tokens=7,
        )
    )

    selection = buffer.select(
        "profile-1",
        "session-1",
        current_region_type=RegionType.CHOICE,
        context_enabled=True,
        settings=ContextSettings(previous_sentence_count=3, token_budget=7),
        now_ns=4,
    )

    assert [entry.sentence_id for entry in selection.entries] == ["latest"]
    assert selection.estimated_tokens == 7


def test_reset_generation_rejects_a_late_record() -> None:
    buffer = DialogueContextBuffer()
    selection = buffer.select(
        "profile-1",
        "session-1",
        current_region_type=RegionType.DIALOGUE,
        context_enabled=True,
        settings=ContextSettings(),
        now_ns=1,
    )
    buffer.reset("profile-1", "session-1", now_ns=2)

    outcome = buffer.record(
        _sentence("late", "This result is late.", observed_at_ns=3),
        expected_generation=selection.generation,
    )

    assert outcome is ContextRecordOutcome.STALE


def test_commit_current_guard_rejects_record_at_append_boundary() -> None:
    buffer = DialogueContextBuffer()
    selection = buffer.select(
        "profile-1",
        "session-1",
        current_region_type=RegionType.DIALOGUE,
        context_enabled=True,
        settings=ContextSettings(),
        now_ns=1,
    )
    checks: list[bool] = []

    outcome = buffer.record(
        _sentence("stale-current", "The target changed.", observed_at_ns=2),
        expected_generation=selection.generation,
        is_current=lambda: checks.append(True) or False,
    )
    after = buffer.select(
        "profile-1",
        "session-1",
        current_region_type=RegionType.DIALOGUE,
        context_enabled=True,
        settings=ContextSettings(),
        now_ns=3,
    )

    assert outcome is ContextRecordOutcome.STALE
    assert checks == [True]
    assert after.entries == ()


def test_explicit_profile_deactivation_prevents_old_history_from_reappearing() -> None:
    buffer = DialogueContextBuffer()
    assert buffer.record(
        _sentence("before-switch", "Do not forget this.", observed_at_ns=1)
    ) is ContextRecordOutcome.ADDED

    first_generation = buffer.activate(None, "session-1", now_ns=2)
    second_generation = buffer.activate("profile-1", "session-1", now_ns=3)
    selection = buffer.select(
        "profile-1",
        "session-1",
        current_region_type=RegionType.DIALOGUE,
        context_enabled=True,
        settings=ContextSettings(),
        now_ns=4,
    )

    assert first_generation == 1
    assert second_generation == 2
    assert selection.entries == ()
    assert selection.reset_reason is ContextResetReason.PROFILE_CHANGED


def test_plain_request_keeps_context_ids_hash_and_translation_off_wire() -> None:
    buffer = DialogueContextBuffer()
    previous = ContextSentence(
        profile_id="private-profile-id",
        session_id="private-session-id",
        capture_group_id="private-capture-id",
        region_id="private-region-id",
        sentence_id="private-sentence-id",
        region_type=RegionType.DIALOGUE,
        source_text="The moon charm can break the seal.",
        translation="달 부적이면 봉인을 깰 수 있어.",
        observed_at_ns=1,
    )
    buffer.record(previous)
    selection = buffer.select(
        previous.profile_id,
        previous.session_id,
        current_region_type=RegionType.CHOICE,
        context_enabled=True,
        settings=ContextSettings(include_previous_translation=False),
        now_ns=2,
    )

    request = build_plain_translation_request(
        _correlation(session_id=previous.session_id),
        "Equip it.",
        context_selection=selection,
    )

    system, user = request.messages
    assert user.content == "Equip it."
    assert system.content.startswith(PLAIN_TRANSLATION_SYSTEM_MESSAGE)
    assert "The moon charm can break the seal." in system.content
    assert previous.translation not in system.content
    for local_value in (
        previous.profile_id,
        previous.session_id,
        previous.capture_group_id,
        previous.region_id,
        previous.sentence_id,
        selection.context_hash,
    ):
        assert local_value not in system.content
        assert local_value not in user.content
    assert request.json_schema is None
    assert request.context_provenance is not None
    assert request.context_provenance.context_hash == selection.context_hash
    assert request.context_provenance.selected_sentence_count == 1


def test_zero_context_keeps_base_system_message_but_local_provenance() -> None:
    selection = DialogueContextBuffer().select(
        "profile-1",
        "session-1",
        current_region_type=RegionType.DIALOGUE,
        context_enabled=True,
        settings=ContextSettings(previous_sentence_count=0),
        now_ns=0,
    )

    request = build_plain_translation_request(
        _correlation(session_id=selection.session_id),
        "Keep moving.",
        context_selection=selection,
    )

    assert request.messages[0].content == PLAIN_TRANSLATION_SYSTEM_MESSAGE
    assert request.context_provenance is not None
    assert request.context_provenance.selected_sentence_count == 0


def test_plain_request_rejects_context_from_another_session() -> None:
    selection = DialogueContextBuffer().select(
        "profile-1",
        "context-session",
        current_region_type=RegionType.DIALOGUE,
        context_enabled=True,
        settings=ContextSettings(previous_sentence_count=0),
        now_ns=0,
    )

    with pytest.raises(ValueError, match="same session"):
        build_plain_translation_request(
            _correlation(session_id="current-session"),
            "Keep moving.",
            context_selection=selection,
        )
