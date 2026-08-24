from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from game_translator.application.progressive_enrichment import (
    ProgressiveEnrichmentScheduler,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationRequest,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
    TranslateDefaultRegion,
)
from game_translator.application.use_cases.translate_profile_regions import (
    ProfileTranslationLifecycle,
    ProfileTranslationRequest,
    ProfileTranslationScope,
    ProfileTranslationStatus,
    TranslateProfileRegions,
)
from game_translator.domain.context import ContextSelection, ContextSentence
from game_translator.domain.models import GameWindow, NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
DEFAULT_ID = "33333333-3333-4333-8333-333333333333"
CHOICE_ID = "44444444-4444-4444-8444-444444444444"
BATTLE_ID = "55555555-5555-4555-8555-555555555555"


def _region(
    region_id: str,
    name: str,
    *,
    additional: bool = False,
    enabled: bool = True,
) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=(RegionType.CHOICE if region_id == CHOICE_ID else RegionType.DIALOGUE),
        rect=NormalizedRect(0.1, 0.2, 0.6, 0.3),
        enabled=enabled,
        is_additional_target=additional,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game", "Game"),
        default_region_id=DEFAULT_ID,
        regions=(
            _region(CHOICE_ID, "Choice", additional=True),
            _region(BATTLE_ID, "Battle", enabled=False),
            _region(DEFAULT_ID, "Dialogue"),
        ),
        created_at=now,
        updated_at=now,
    )


def _window() -> GameWindow:
    return GameWindow(
        window_id=1,
        process_id=2,
        process_name="Game.exe",
        window_class="Game",
        title="Game",
        client_x=0,
        client_y=0,
        client_width=1280,
        client_height=720,
        minimized=False,
    )


class FakeRegionRunner(TranslateDefaultRegion):
    def __init__(
        self,
        statuses: dict[str, DefaultRegionTranslationStatus] | None = None,
    ) -> None:
        self.statuses = statuses or {}
        self.requests: list[DefaultRegionTranslationRequest] = []

    def execute(
        self,
        request: DefaultRegionTranslationRequest,
        *,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[object], bool],
        preview_sink=None,
    ) -> DefaultRegionTranslationResult:
        del is_cancelled, is_current
        self.requests.append(request)
        region_id = request.correlation.regions[0].region_id
        status = self.statuses.get(region_id, DefaultRegionTranslationStatus.SUCCEEDED)
        timings = DefaultRegionTranslationTimings(
            stage1_first_token_ms=(
                1.0 if status is DefaultRegionTranslationStatus.SUCCEEDED else None
            ),
            stage1_ai_ms=2.0 if status is DefaultRegionTranslationStatus.SUCCEEDED else 0.0,
            total_stage1_ms=3.0,
        )
        if status is DefaultRegionTranslationStatus.SUCCEEDED:
            if preview_sink is not None:
                preview_sink.update(
                    DefaultRegionTranslationPreview(
                        request.correlation,
                        f"source-{region_id}",
                        f"번역-{region_id}",
                        1.0,
                    )
                )
            return DefaultRegionTranslationResult(
                status,
                request.correlation,
                f"source-{region_id}",
                f"번역-{region_id}",
                0.9,
                None,
                timings,
            )
        return DefaultRegionTranslationResult(
            status,
            request.correlation,
            None,
            None,
            None,
            None,
            timings,
        )


class ProgressSink:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def preview(self, region, preview) -> None:
        self.events.append(("preview", region.id))

    def clear(self, correlation) -> None:
        self.events.append(("clear", correlation.regions[0].region_id))

    def commit(self, region, result) -> None:
        self.events.append(("commit", region.id))

    def failed(self, region, status) -> None:
        self.events.append(("failed", region.id))


class EnrichmentSink:
    def __init__(self) -> None:
        self.region_ids: list[str] = []
        self.groups: list[tuple[str, str]] = []
        self.sealed: list[str] = []
        self.aborted: list[str] = []
        self.context_selections: list[ContextSelection | None] = []
        self.closed = False

    def begin_group(self, capture_group_id: str, session_id: str) -> None:
        self.groups.append((capture_group_id, session_id))

    def enqueue(self, region, result, context_selection=None) -> None:
        self.region_ids.append(region.id)
        self.context_selections.append(context_selection)

    def seal_group(self, capture_group_id: str) -> bool:
        self.sealed.append(capture_group_id)
        return True

    def abort_group(self, capture_group_id: str) -> bool:
        self.aborted.append(capture_group_id)
        return True

    def close(self) -> None:
        self.closed = True


def _ids() -> Callable[[], str]:
    values = iter(f"id-{index}" for index in range(20))
    return lambda: next(values)


def test_profile_translation_commits_default_then_additional_progressively() -> None:
    runner = FakeRegionRunner()
    progress = ProgressSink()
    enrichment = EnrichmentSink()
    coordinator = TranslateProfileRegions(runner, id_factory=_ids())

    result = coordinator.execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        progress_sink=progress,
        enrichment_queue=enrichment,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert [event for event in progress.events if event[0] == "commit"] == [
        ("commit", DEFAULT_ID),
        ("commit", CHOICE_ID),
    ]
    assert [item.region.id for item in result.regions] == [DEFAULT_ID, CHOICE_ID]
    assert [request.correlation.capture_group_id for request in runner.requests] == [
        result.capture_group_id,
        result.capture_group_id,
    ]
    assert progress.events == [
        ("preview", DEFAULT_ID),
        ("commit", DEFAULT_ID),
        ("preview", CHOICE_ID),
        ("commit", CHOICE_ID),
    ]
    assert enrichment.region_ids == [DEFAULT_ID, CHOICE_ID]
    assert enrichment.groups == [(result.capture_group_id, "session")]
    assert enrichment.sealed == [result.capture_group_id]
    assert enrichment.aborted == []


def test_profile_translation_reports_partial_without_committing_invalid_region() -> None:
    runner = FakeRegionRunner({CHOICE_ID: DefaultRegionTranslationStatus.TRANSLATION_INVALID})
    progress = ProgressSink()

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        progress_sink=progress,
    )

    assert result.status is ProfileTranslationStatus.PARTIAL
    assert ("commit", DEFAULT_ID) in progress.events
    assert ("failed", CHOICE_ID) in progress.events
    assert ("commit", CHOICE_ID) not in progress.events


def test_profile_translation_stops_before_next_region_when_group_becomes_stale() -> None:
    runner = FakeRegionRunner()
    progress = ProgressSink()
    checks = iter((True, True, False))

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: next(checks),
        progress_sink=progress,
    )

    assert result.status is ProfileTranslationStatus.STALE
    assert len(runner.requests) == 1
    assert progress.events == [
        ("preview", DEFAULT_ID),
        ("clear", DEFAULT_ID),
    ]


def test_selected_scope_runs_one_enabled_region() -> None:
    runner = FakeRegionRunner()

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.SELECTED,
            selected_region_id=CHOICE_ID,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert [request.correlation.regions[0].region_id for request in runner.requests] == [CHOICE_ID]


def test_enrichment_queue_failure_never_blocks_fast_region_commits() -> None:
    class FailingEnrichmentQueue(EnrichmentSink):
        def enqueue(self, region, result, context_selection=None) -> None:
            del region, result, context_selection
            raise RuntimeError("background enrichment unavailable")

    runner = FakeRegionRunner()
    progress = ProgressSink()

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        progress_sink=progress,
        enrichment_queue=FailingEnrichmentQueue(),
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert [event for event in progress.events if event[0] == "commit"] == [
        ("commit", DEFAULT_ID),
        ("commit", CHOICE_ID),
    ]


def test_recent_duplicate_fast_result_skips_enrichment_but_keeps_overlay_commit() -> None:
    enrichment = EnrichmentSink()
    progress = ProgressSink()
    persistence_calls: list[str] = []
    result = TranslateProfileRegions(
        FakeRegionRunner(),
        id_factory=_ids(),
    ).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        progress_sink=progress,
        enrichment_queue=enrichment,
        fast_persistence_recorder=lambda region, _result, _selection: (
            persistence_calls.append(region.id) or False
        ),
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert ("commit", DEFAULT_ID) in progress.events
    assert persistence_calls == [DEFAULT_ID]
    assert enrichment.region_ids == []


def test_same_group_dialogue_commit_is_available_to_choice_context_selector() -> None:
    runner = FakeRegionRunner()
    enrichment = EnrichmentSink()
    recorded_selection: ContextSelection | None = None
    selected: list[tuple[str, ContextSelection | None]] = []

    def select_context(region: OcrRegion) -> ContextSelection | None:
        selected.append((region.id, recorded_selection))
        return recorded_selection

    def record_context(
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
        selection: ContextSelection | None,
    ) -> None:
        nonlocal recorded_selection
        assert selection is recorded_selection
        if region.id != DEFAULT_ID:
            return
        correlated = result.correlation.regions[0]
        recorded_selection = ContextSelection(
            profile_id=PROFILE_ID,
            session_id="session",
            entries=(
                ContextSentence(
                    profile_id=PROFILE_ID,
                    session_id="session",
                    capture_group_id=result.correlation.capture_group_id,
                    region_id=region.id,
                    sentence_id=correlated.sentence_id,
                    region_type=region.region_type,
                    source_text=result.source_text or "",
                    translation=result.translation or "",
                    observed_at_ns=1,
                ),
            ),
            context_hash="a" * 64,
            estimated_tokens=8,
            generation=1,
        )

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        enrichment_queue=enrichment,
        context_selector=select_context,
        context_recorder=record_context,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert selected[0] == (DEFAULT_ID, None)
    assert selected[1] == (CHOICE_ID, recorded_selection)
    assert runner.requests[0].context_selection is None
    assert runner.requests[1].context_selection is recorded_selection
    assert enrichment.context_selections == [None, recorded_selection]


def test_optional_context_recorder_error_does_not_retract_fast_commits() -> None:
    runner = FakeRegionRunner()
    progress = ProgressSink()

    def fail_recorder(
        _region: OcrRegion,
        _result: DefaultRegionTranslationResult,
        _selection: ContextSelection | None,
    ) -> None:
        raise RuntimeError("context buffer is temporarily unavailable")

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        progress_sink=progress,
        context_selector=lambda _region: None,
        context_recorder=fail_recorder,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert [event for event in progress.events if event[0] == "commit"] == [
        ("commit", DEFAULT_ID),
        ("commit", CHOICE_ID),
    ]


def test_context_selector_error_stops_before_capture_or_model_work() -> None:
    runner = FakeRegionRunner()
    progress = ProgressSink()

    def fail_selector(_region: OcrRegion) -> ContextSelection | None:
        raise RuntimeError("private context state")

    result = TranslateProfileRegions(runner, id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        progress_sink=progress,
        context_selector=fail_selector,
    )

    assert result.status is ProfileTranslationStatus.FAILED
    assert result.regions == ()
    assert runner.requests == []
    assert progress.events == []
    assert "private context state" not in repr(result)


def test_cancellation_after_region_result_clears_preview_without_committing() -> None:
    cancelled = False

    class CancellingRunner(FakeRegionRunner):
        def execute(self, *args, **kwargs) -> DefaultRegionTranslationResult:
            nonlocal cancelled
            result = super().execute(*args, **kwargs)
            cancelled = True
            return result

    progress = ProgressSink()
    result = TranslateProfileRegions(CancellingRunner(), id_factory=_ids()).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT,
        ),
        is_cancelled=lambda: cancelled,
        is_current=lambda _group: True,
        progress_sink=progress,
    )

    assert result.status is ProfileTranslationStatus.CANCELLED
    assert progress.events == [
        ("preview", DEFAULT_ID),
        ("clear", DEFAULT_ID),
    ]


def test_generation_change_inside_final_guard_prevents_all_fast_commit_effects() -> None:
    lifecycle = ProfileTranslationLifecycle()
    runner = FakeRegionRunner()
    progress = ProgressSink()
    enrichment = EnrichmentSink()
    recorded: list[str] = []
    current_checks = 0

    def is_current(_group: str) -> bool:
        nonlocal current_checks
        current_checks += 1
        if current_checks == 3:
            lifecycle.begin_group("replacement-group")
        return True

    result = TranslateProfileRegions(
        runner,
        id_factory=_ids(),
        lifecycle=lifecycle,
    ).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT,
        ),
        is_cancelled=lambda: False,
        is_current=is_current,
        progress_sink=progress,
        enrichment_queue=enrichment,
        context_recorder=lambda region, _result, _selection: recorded.append(region.id),
    )

    assert result.status is ProfileTranslationStatus.STALE
    assert result.regions == ()
    assert progress.events == [
        ("preview", DEFAULT_ID),
        ("clear", DEFAULT_ID),
    ]
    assert recorded == []
    assert enrichment.region_ids == []
    assert enrichment.aborted == [result.capture_group_id]


def test_generation_change_suppresses_stale_region_failure_notification() -> None:
    lifecycle = ProfileTranslationLifecycle()
    progress = ProgressSink()
    current_checks = 0

    def is_current(_group: str) -> bool:
        nonlocal current_checks
        current_checks += 1
        if current_checks == 3:
            lifecycle.begin_group("replacement-group")
        return True

    result = TranslateProfileRegions(
        FakeRegionRunner(
            {DEFAULT_ID: DefaultRegionTranslationStatus.TRANSLATION_INVALID},
        ),
        id_factory=_ids(),
        lifecycle=lifecycle,
    ).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT,
        ),
        is_cancelled=lambda: False,
        is_current=is_current,
        progress_sink=progress,
    )

    assert result.status is ProfileTranslationStatus.STALE
    assert result.regions == ()
    assert ("failed", DEFAULT_ID) not in progress.events


def test_cancelled_fast_group_aborts_already_queued_enrichment() -> None:
    class DeferredWorkFactory:
        def build_stage1(self, region, fast_result):
            del region, fast_result
            raise AssertionError("aborted work must never execute")

        def build_stage2(self, stage1_work, stage1_result):
            del stage1_work, stage1_result
            raise AssertionError("aborted work must never execute")

    scheduler = ProgressiveEnrichmentScheduler(DeferredWorkFactory())
    result = TranslateProfileRegions(
        FakeRegionRunner(
            {CHOICE_ID: DefaultRegionTranslationStatus.CANCELLED},
        ),
        id_factory=_ids(),
    ).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        enrichment_queue=scheduler,
    )

    assert result.status is ProfileTranslationStatus.CANCELLED
    assert [item.region.id for item in result.regions] == [DEFAULT_ID]
    assert scheduler.pending_counts == (0, 0)
    assert scheduler.fast_group_sealed is False


def test_public_cancel_active_aborts_sealed_but_pending_enrichment() -> None:
    class DeferredWorkFactory:
        def build_stage1(self, region, fast_result):
            del region, fast_result
            raise AssertionError("cancelled pending work must never execute")

        def build_stage2(self, stage1_work, stage1_result):
            del stage1_work, stage1_result
            raise AssertionError("cancelled pending work must never execute")

    scheduler = ProgressiveEnrichmentScheduler(DeferredWorkFactory())
    coordinator = TranslateProfileRegions(FakeRegionRunner(), id_factory=_ids())
    result = coordinator.execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        enrichment_queue=scheduler,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert scheduler.pending_counts == (1, 0)
    assert scheduler.fast_group_sealed is True
    assert coordinator.cancel_active() is True
    assert scheduler.pending_counts == (0, 0)
    assert scheduler.fast_group_sealed is False
    coordinator.close()
    coordinator.close()
    assert coordinator.lifecycle.closed is True
    assert scheduler.closed is False


def test_progress_commit_failure_aborts_previously_queued_enrichment() -> None:
    class DeferredWorkFactory:
        def build_stage1(self, region, fast_result):
            del region, fast_result
            raise AssertionError("aborted work must never execute")

        def build_stage2(self, stage1_work, stage1_result):
            del stage1_work, stage1_result
            raise AssertionError("aborted work must never execute")

    class FailingProgress(ProgressSink):
        def commit(self, region, result) -> None:
            del result
            if region.id == CHOICE_ID:
                raise RuntimeError("Qt progress bridge unavailable")
            self.events.append(("commit", region.id))

    scheduler = ProgressiveEnrichmentScheduler(DeferredWorkFactory())
    coordinator = TranslateProfileRegions(FakeRegionRunner(), id_factory=_ids())

    with pytest.raises(RuntimeError, match="Qt progress bridge unavailable"):
        coordinator.execute(
            ProfileTranslationRequest(
                _window(),
                _profile(),
                "session",
                ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
            ),
            is_cancelled=lambda: False,
            is_current=lambda _group: True,
            progress_sink=FailingProgress(),
            enrichment_queue=scheduler,
        )

    assert scheduler.pending_counts == (0, 0)
    assert scheduler.fast_group_sealed is False


def test_scheduler_is_directly_usable_as_the_optional_fast_enrichment_queue() -> None:
    class DeferredWorkFactory:
        def build_stage1(self, region, fast_result):
            del region, fast_result
            raise AssertionError("structured work must remain deferred")

        def build_stage2(self, stage1_work, stage1_result):
            del stage1_work, stage1_result
            raise AssertionError("structured work must remain deferred")

    scheduler = ProgressiveEnrichmentScheduler(DeferredWorkFactory())
    result = TranslateProfileRegions(
        FakeRegionRunner(),
        id_factory=_ids(),
    ).execute(
        ProfileTranslationRequest(
            _window(),
            _profile(),
            "session",
            ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        ),
        is_cancelled=lambda: False,
        is_current=lambda _group: True,
        enrichment_queue=scheduler,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert scheduler.pending_counts == (2, 0)
