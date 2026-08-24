from __future__ import annotations

import threading
from datetime import UTC, datetime
from itertools import count

from game_translator.application.use_cases import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
)
from game_translator.bootstrap.application import _RuntimeDialogueContext
from game_translator.domain.context import ContextRecordOutcome, ContextSettings
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.window_matcher import WindowMatcher

PROFILE_A = "11111111-1111-4111-8111-111111111111"
PROFILE_B = "22222222-2222-4222-8222-222222222222"
REGION_A = "33333333-3333-4333-8333-333333333333"
REGION_B = "44444444-4444-4444-8444-444444444444"


def _profile(profile_id: str, region_id: str) -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id=region_id,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0.5, 1, 0.5),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=profile_id,
        game_id="55555555-5555-4555-8555-555555555555",
        game_name="Game",
        name=f"Profile {profile_id[-1]}",
        matcher=WindowMatcher("Game.exe", "Game", r"\AGame\Z"),
        default_region_id=region_id,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def _result(profile: GameProfile) -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=TranslationCorrelation(
            request_id="request",
            capture_group_id="capture",
            session_id="session",
            stage=TranslationStage.STAGE_1,
            regions=(
                RegionSentenceCorrelation(
                    profile.default_region_id,
                    "sentence",
                ),
            ),
        ),
        source_text="The gate is open.",
        translation="문이 열려 있다.",
        mean_confidence=0.95,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=10,
            stage1_first_preview_ms=11,
            stage1_ai_ms=20,
            total_stage1_ms=30,
        ),
    )


class _Repository:
    def __init__(self) -> None:
        self.fail = False
        self.block_profile_id: str | None = None
        self.load_started = threading.Event()
        self.release_load = threading.Event()

    def load(self, profile_id: str) -> ContextSettings:
        if self.fail:
            raise RuntimeError("injected context settings failure")
        if profile_id == self.block_profile_id:
            self.load_started.set()
            if not self.release_load.wait(timeout=1):
                raise TimeoutError("test did not release Context settings load")
        return ContextSettings(previous_sentence_count=1)

    def save(self, _profile_id: str, _settings: ContextSettings) -> None:
        raise AssertionError("save is not used")

    def delete(self, _profile_id: str) -> bool:
        raise AssertionError("delete is not used")


def test_profile_and_settings_snapshot_changes_atomically() -> None:
    repository = _Repository()
    runtime = _RuntimeDialogueContext(
        repository,
        "session",
        report_error=lambda _message, _error: None,
        clock_ns=count().__next__,
    )
    profile_a = _profile(PROFILE_A, REGION_A)
    profile_b = _profile(PROFILE_B, REGION_B)
    runtime.activate(profile_a)
    repository.block_profile_id = profile_b.id

    activation = threading.Thread(target=lambda: runtime.activate(profile_b))
    activation.start()
    assert repository.load_started.wait(timeout=1)

    assert runtime.select(profile_b, profile_b.default_region) is None
    repository.release_load.set()
    activation.join(timeout=1)
    assert not activation.is_alive()
    assert runtime.select(profile_b, profile_b.default_region) is not None


def test_settings_load_failure_disables_only_context_recording() -> None:
    repository = _Repository()
    repository.fail = True
    errors: list[tuple[str, Exception]] = []
    runtime = _RuntimeDialogueContext(
        repository,
        "session",
        report_error=lambda message, error: errors.append((message, error)),
        clock_ns=count().__next__,
    )
    profile = _profile(PROFILE_A, REGION_A)

    runtime.activate(profile)
    selection = runtime.select(profile, profile.default_region)

    assert selection is not None
    assert selection.entries == ()
    assert runtime.record(
        profile,
        profile.default_region,
        _result(profile),
        selection,
    ) is ContextRecordOutcome.STALE
    assert len(errors) == 1
    assert "settings" in errors[0][0]


def test_record_rechecks_current_state_at_buffer_commit_boundary() -> None:
    repository = _Repository()
    runtime = _RuntimeDialogueContext(
        repository,
        "session",
        report_error=lambda _message, _error: None,
        clock_ns=count().__next__,
    )
    profile = _profile(PROFILE_A, REGION_A)
    runtime.activate(profile)
    selection = runtime.select(profile, profile.default_region)
    assert selection is not None
    commit_checks: list[bool] = []

    outcome = runtime.record(
        profile,
        profile.default_region,
        _result(profile),
        selection,
        is_current=lambda: commit_checks.append(True) or False,
    )
    after = runtime.select(profile, profile.default_region)

    assert outcome is ContextRecordOutcome.STALE
    assert commit_checks == [True]
    assert after is not None
    assert after.entries == ()


def test_profile_switch_rotates_and_ends_learning_sessions() -> None:
    ended: list[str] = []
    session_ids = iter(("session-2", "session-3"))
    runtime = _RuntimeDialogueContext(
        _Repository(),
        "session-1",
        report_error=lambda _message, _error: None,
        clock_ns=count().__next__,
        session_id_factory=lambda: next(session_ids),
        session_ended=ended.append,
    )
    profile_a = _profile(PROFILE_A, REGION_A)
    profile_b = _profile(PROFILE_B, REGION_B)

    runtime.activate(profile_a)
    assert runtime.session_id == "session-1"
    runtime.activate(profile_b)
    assert runtime.session_id == "session-2"
    runtime.activate(None)
    assert runtime.session_id == "session-2"
    runtime.activate(profile_a)
    assert runtime.session_id == "session-3"
    assert ended == ["session-1", "session-2"]


def test_applying_profile_context_settings_resets_memory_snapshot() -> None:
    runtime = _RuntimeDialogueContext(
        _Repository(),
        "session",
        report_error=lambda _message, _error: None,
        clock_ns=count().__next__,
    )
    profile = _profile(PROFILE_A, REGION_A)
    runtime.activate(profile)
    selection = runtime.select(profile, profile.default_region)
    assert selection is not None
    assert runtime.record(
        profile,
        profile.default_region,
        _result(profile),
        selection,
    ) is ContextRecordOutcome.ADDED

    runtime.apply_settings(
        profile.id,
        ContextSettings(enabled=False),
    )

    disabled = runtime.select(profile, profile.default_region)
    assert disabled is not None
    assert disabled.entries == ()
