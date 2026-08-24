from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from threading import Event, Thread

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatMessage,
    ChatRole,
    GuardedCommitOutcome,
    TranslationCommitOutcome,
)
from game_translator.application.progressive_enrichment import (
    EnrichmentEnqueueOutcome,
    EnrichmentRunStatus,
    ProgressiveEnrichmentScheduler,
    StructuredEnrichmentWork,
)
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
    Stage2ValidationContext,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
)
from game_translator.application.use_cases.translate_structured import (
    TranslationExecutionResult,
    TranslationExecutionStatus,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.models import (
    CapturedFrame,
    NormalizedRect,
    PixelRect,
    RegionType,
)
from game_translator.domain.ocr import OcrBounds, OcrRecognitionOptions
from game_translator.domain.profile import OcrRegion
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    TranslationCorrelation,
    TranslationStage,
)

REGION_1 = "11111111-1111-4111-8111-111111111111"
REGION_2 = "22222222-2222-4222-8222-222222222222"


def _region(region_id: str, name: str) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 1),
        enabled=True,
        is_additional_target=region_id != REGION_1,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _fast_result(
    region_id: str,
    sentence_id: str,
    *,
    group_id: str = "group-1",
    session_id: str = "session-1",
    source: str = "Take the lantern.",
) -> DefaultRegionTranslationResult:
    correlation = TranslationCorrelation(
        request_id=f"fast-{sentence_id}",
        capture_group_id=group_id,
        session_id=session_id,
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation(region_id, sentence_id),),
    )
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=correlation,
        source_text=source,
        translation="등불을 가져가.",
        mean_confidence=0.99,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=0.1,
            stage1_ai_ms=0.2,
            total_stage1_ms=0.3,
        ),
    )


class WorkFactory:
    def __init__(self, *, fail_stage2: bool = False) -> None:
        self.fail_stage2 = fail_stage2
        self.built: list[tuple[TranslationStage, str]] = []

    def build_stage1(
        self,
        region,
        fast_result,
        context_selection=None,
    ) -> StructuredEnrichmentWork:
        del context_selection
        source = fast_result.source_text
        assert source is not None
        fast_region = fast_result.correlation.regions[0]
        item_id = f"item-{fast_region.sentence_id}"
        correlation = TranslationCorrelation(
            request_id=f"structured-{fast_region.sentence_id}",
            capture_group_id=fast_result.correlation.capture_group_id,
            session_id=fast_result.correlation.session_id,
            stage=TranslationStage.STAGE_1,
            regions=(RegionSentenceCorrelation(region.id, fast_region.sentence_id, (item_id,)),),
        )
        self.built.append((TranslationStage.STAGE_1, fast_region.sentence_id))
        return StructuredEnrichmentWork(
            ChatCompletionRequest(
                correlation,
                (
                    ChatMessage(ChatRole.SYSTEM, "Extract learning items."),
                    ChatMessage(ChatRole.USER, source),
                ),
            ),
            Stage1ValidationContext(
                correlation,
                (Stage1RegionInput(region.id, source),),
            ),
        )

    def build_stage2(self, stage1_work, stage1_result) -> StructuredEnrichmentWork:
        if self.fail_stage2:
            raise RuntimeError("raw-source-must-not-escape")
        stage1_correlation = stage1_work.correlation
        stage2_regions = tuple(
            RegionSentenceCorrelation(
                correlated.region_id,
                correlated.sentence_id,
                tuple(
                    item.item_id
                    for result_region in stage1_result.regions
                    if result_region.region_id == correlated.region_id
                    for item in result_region.items
                ),
            )
            for correlated in stage1_correlation.regions
        )
        correlation = TranslationCorrelation(
            request_id=f"{stage1_correlation.request_id}:stage2",
            capture_group_id=stage1_correlation.capture_group_id,
            session_id=stage1_correlation.session_id,
            stage=TranslationStage.STAGE_2,
            regions=stage2_regions,
        )
        self.built.append((TranslationStage.STAGE_2, correlation.regions[0].sentence_id))
        return StructuredEnrichmentWork(
            ChatCompletionRequest(
                correlation,
                (
                    ChatMessage(ChatRole.SYSTEM, "Add short details."),
                    ChatMessage(ChatRole.USER, "validated Stage 1 items"),
                ),
            ),
            Stage2ValidationContext(
                correlation,
                stage1_correlation,
                stage1_result,
            ),
        )


class OverlaySink:
    def __init__(self) -> None:
        self.commits: list[TranslationCorrelation] = []

    def commit(self, correlation, result) -> None:
        del result
        self.commits.append(correlation)


class FailingDatabaseSink:
    def __init__(self) -> None:
        self.commits: list[TranslationCorrelation] = []

    def commit(self, correlation, result) -> None:
        del result
        self.commits.append(correlation)
        raise RuntimeError("database unavailable")


class HitResultCache:
    def __init__(self) -> None:
        self.lookups: list[TranslationCorrelation] = []

    def lookup(self, work):
        self.lookups.append(work.correlation)
        return _structured_result(work.correlation)

    def store(self, work, result) -> bool:
        del work, result
        raise AssertionError("a cache hit must not be stored again")


class UnexpectedExecutor:
    def execute(self, request, context):
        del request, context
        raise AssertionError("structured provider must not run on a cache hit")


class CommittingExecutor:
    def __init__(
        self,
        scheduler: ProgressiveEnrichmentScheduler,
        *,
        before_commit: Callable[[TranslationCorrelation], None] | None = None,
    ) -> None:
        self.scheduler = scheduler
        self.before_commit = before_commit
        self.executed: list[TranslationCorrelation] = []

    def execute(self, request, context) -> TranslationExecutionResult:
        del context
        correlation = request.correlation
        self.executed.append(correlation)
        result = _structured_result(correlation)
        if self.before_commit is not None:
            self.before_commit(correlation)
        outcome = self.scheduler.commit_if_current(
            correlation,
            lambda overlay_allowed: self.scheduler.commit(
                correlation,
                result,
                overlay_allowed=overlay_allowed,
            ),
        )
        status = {
            GuardedCommitOutcome.COMMITTED: TranslationExecutionStatus.COMMITTED,
            GuardedCommitOutcome.DATABASE_ONLY: (TranslationExecutionStatus.DATABASE_ONLY),
            GuardedCommitOutcome.CANCELLED: TranslationExecutionStatus.CANCELLED,
            GuardedCommitOutcome.STALE: TranslationExecutionStatus.STALE,
            GuardedCommitOutcome.COMMIT_FAILED: (TranslationExecutionStatus.COMMIT_FAILED),
        }[outcome]
        committed_result = (
            result
            if status
            in {
                TranslationExecutionStatus.COMMITTED,
                TranslationExecutionStatus.DATABASE_ONLY,
            }
            else None
        )
        return TranslationExecutionResult(status, committed_result, 1, 0)


def _structured_result(correlation: TranslationCorrelation):
    if correlation.stage is TranslationStage.STAGE_1:
        return Stage1Result(
            tuple(
                Stage1RegionResult(
                    region.region_id,
                    "등불을 가져가.",
                    (
                        Stage1Item(
                            region.item_ids[0],
                            LearningItemKind.WORD,
                            "lantern",
                            "등불",
                        ),
                    ),
                )
                for region in correlation.regions
            )
        )
    return Stage2Result(
        tuple(
            Stage2Detail(item_id, "lantern", "휴대용 등불을 뜻한다.", ())
            for region in correlation.regions
            for item_id in region.item_ids
        )
    )


def test_scheduler_does_not_publish_or_cache_when_database_commit_fails() -> None:
    overlay = OverlaySink()
    database = FailingDatabaseSink()
    scheduler = ProgressiveEnrichmentScheduler(
        WorkFactory(),
        database_sink=database,
        overlay_sink=overlay,
    )
    correlation = TranslationCorrelation(
        request_id="structured-failed",
        capture_group_id="group-failed",
        session_id="session-failed",
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation(REGION_1, "sentence-failed", ("item-failed",)),
        ),
    )

    outcome = scheduler.commit(
        correlation,
        _structured_result(correlation),
        overlay_allowed=True,
    )

    assert outcome is TranslationCommitOutcome.FAILED
    assert database.commits == [correlation]
    assert overlay.commits == []
    assert scheduler.session_sink.records_for_session("session-failed") == ()


def test_scheduler_commits_structured_cache_hit_without_running_provider() -> None:
    result_cache = HitResultCache()
    overlay = OverlaySink()
    scheduler = ProgressiveEnrichmentScheduler(
        WorkFactory(),
        overlay_sink=overlay,
        result_cache=result_cache,
    )
    scheduler.begin_group("group-1", "session-1")
    fast = _fast_result(REGION_1, "sentence-cache")
    assert scheduler.enqueue(_region(REGION_1, "Main"), fast) is (
        EnrichmentEnqueueOutcome.ENQUEUED
    )

    result = scheduler.run_next(UnexpectedExecutor())

    assert result.status is EnrichmentRunStatus.STAGE1_COMMITTED
    assert len(result_cache.lookups) == 1
    assert overlay.commits == [result_cache.lookups[0]]


def test_scheduler_runs_all_stage1_work_before_stage2_and_deduplicates() -> None:
    factory = WorkFactory()
    overlay = OverlaySink()
    scheduler = ProgressiveEnrichmentScheduler(factory, overlay_sink=overlay)
    scheduler.begin_group("group-1", "session-1")
    first = _fast_result(REGION_1, "sentence-1")
    second = _fast_result(REGION_2, "sentence-2")

    assert scheduler.enqueue(_region(REGION_1, "Main"), first) is (
        EnrichmentEnqueueOutcome.ENQUEUED
    )
    assert scheduler.enqueue(_region(REGION_1, "Main"), first) is (
        EnrichmentEnqueueOutcome.DUPLICATE
    )
    scheduler.enqueue(_region(REGION_2, "Extra"), second)
    executor = CommittingExecutor(scheduler)

    first_run = scheduler.run_next(executor)
    assert first_run.status is EnrichmentRunStatus.STAGE1_COMMITTED
    assert scheduler.pending_counts == (1, 1)
    second_run = scheduler.run_next(executor)
    assert second_run.status is EnrichmentRunStatus.STAGE1_COMMITTED
    assert [correlation.stage for correlation in executor.executed] == [
        TranslationStage.STAGE_1,
        TranslationStage.STAGE_1,
    ]
    waiting = scheduler.run_next(executor)
    assert waiting.status is EnrichmentRunStatus.WAITING_FOR_FAST_GROUP
    assert scheduler.seal_group("group-1") is True
    third_run = scheduler.run_next(executor)
    assert third_run.status is EnrichmentRunStatus.STAGE2_COMMITTED
    assert executor.executed[-1].stage is TranslationStage.STAGE_2


def test_scheduler_preserves_the_exact_context_selection_for_stage1_work() -> None:
    selected = ContextSelection(
        profile_id="profile-1",
        session_id="session-1",
        entries=(),
        context_hash="a" * 64,
        estimated_tokens=0,
        generation=7,
    )
    received = []

    class ContextAwareFactory(WorkFactory):
        def build_stage1(
            self,
            region,
            fast_result,
            context_selection=None,
        ) -> StructuredEnrichmentWork:
            received.append(context_selection)
            return super().build_stage1(region, fast_result)

    scheduler = ProgressiveEnrichmentScheduler(ContextAwareFactory())
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(
        _region(REGION_1, "Main"),
        _fast_result(REGION_1, "sentence-1"),
        selected,
    )

    scheduler.run_next(CommittingExecutor(scheduler))

    assert received == [selected]


def test_new_group_drops_previous_pending_work_but_keeps_committed_history() -> None:
    scheduler = ProgressiveEnrichmentScheduler(WorkFactory())
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(_region(REGION_1, "Main"), _fast_result(REGION_1, "old-1"))
    scheduler.enqueue(_region(REGION_2, "Extra"), _fast_result(REGION_2, "old-2"))
    assert scheduler.run_next(CommittingExecutor(scheduler)).status is (
        EnrichmentRunStatus.STAGE1_COMMITTED
    )
    assert scheduler.pending_counts == (1, 1)

    scheduler.begin_group("group-2", "session-1")
    scheduler.enqueue(
        _region(REGION_1, "Main"),
        _fast_result(REGION_1, "new-1", group_id="group-2"),
    )

    assert scheduler.pending_counts == (1, 0)
    assert len(scheduler.session_sink.records_for_session("session-1")) == 1


def test_started_old_stage2_is_history_only_after_new_group() -> None:
    factory = WorkFactory()
    overlay = OverlaySink()
    scheduler = ProgressiveEnrichmentScheduler(factory, overlay_sink=overlay)
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(_region(REGION_1, "Main"), _fast_result(REGION_1, "old"))
    scheduler.run_next(CommittingExecutor(scheduler))
    scheduler.seal_group("group-1")

    def switch_group(correlation: TranslationCorrelation) -> None:
        if correlation.stage is TranslationStage.STAGE_2:
            scheduler.begin_group("group-2", "session-1")

    result = scheduler.run_next(CommittingExecutor(scheduler, before_commit=switch_group))

    assert result.status is EnrichmentRunStatus.HISTORY_ONLY
    records = scheduler.session_sink.records_for_session("session-1")
    assert [record.correlation.stage for record in records] == [
        TranslationStage.STAGE_1,
        TranslationStage.STAGE_2,
    ]
    assert [record.overlay_published for record in records] == [True, False]
    assert len(overlay.commits) == 1


def test_running_old_stage1_becomes_stale_and_never_enters_history() -> None:
    scheduler = ProgressiveEnrichmentScheduler(WorkFactory())
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(_region(REGION_1, "Main"), _fast_result(REGION_1, "old"))

    result = scheduler.run_next(
        CommittingExecutor(
            scheduler,
            before_commit=lambda _correlation: scheduler.begin_group(
                "group-2",
                "session-1",
            ),
        )
    )

    assert result.status is EnrichmentRunStatus.STALE
    assert scheduler.session_sink.records_for_session("session-1") == ()


def test_stage2_factory_failure_does_not_rewrite_stage1_success_or_expose_raw() -> None:
    scheduler = ProgressiveEnrichmentScheduler(WorkFactory(fail_stage2=True))
    scheduler.begin_group("group-1", "session-1")
    fast = _fast_result(
        REGION_1,
        "sentence-1",
        source="private raw source text",
    )
    scheduler.enqueue(_region(REGION_1, "Main"), fast)

    result = scheduler.run_next(CommittingExecutor(scheduler))

    assert result.status is EnrichmentRunStatus.STAGE1_COMMITTED
    assert result.error_type == "RuntimeError"
    assert "private raw source text" not in repr(result)
    assert scheduler.pending_counts == (0, 0)


def test_stage1_factory_error_reports_type_only_without_raw_message() -> None:
    class FailingFactory(WorkFactory):
        def build_stage1(self, region, fast_result):
            del region, fast_result
            raise RuntimeError("private raw prompt and provider secret")

    scheduler = ProgressiveEnrichmentScheduler(FailingFactory())
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(_region(REGION_1, "Main"), _fast_result(REGION_1, "sentence"))

    result = scheduler.run_next(CommittingExecutor(scheduler))

    assert result.status is EnrichmentRunStatus.FAILED
    assert result.error_type == "RuntimeError"
    assert "private" not in repr(result)
    assert "secret" not in repr(result)


def test_abort_group_cooperatively_cancels_running_stage1_by_public_identity() -> None:
    scheduler = ProgressiveEnrichmentScheduler(WorkFactory())
    scheduler.begin_group("group-1", "session-1")
    region = _region(REGION_1, "Main")
    fast = _fast_result(REGION_1, "sentence-1")
    scheduler.enqueue(region, fast)
    observed_active: list[TranslationCorrelation] = []

    def abort(correlation: TranslationCorrelation) -> None:
        assert scheduler.active_correlation == correlation
        observed_active.append(correlation)
        assert scheduler.abort_group("group-1") is True

    result = scheduler.run_next(
        CommittingExecutor(scheduler, before_commit=abort),
    )

    assert result.status is EnrichmentRunStatus.CANCELLED
    assert observed_active == [result.correlation]
    assert scheduler.active_correlation is None
    assert scheduler.pending_counts == (0, 0)
    assert scheduler.session_sink.records_for_session("session-1") == ()
    assert scheduler.enqueue(region, fast) is EnrichmentEnqueueOutcome.STALE_GROUP


def test_abort_during_stage1_work_build_is_classified_as_cancelled() -> None:
    scheduler: ProgressiveEnrichmentScheduler

    class AbortingFactory(WorkFactory):
        def build_stage1(self, region, fast_result) -> StructuredEnrichmentWork:
            work = super().build_stage1(region, fast_result)
            assert scheduler.abort_group("group-1") is True
            return work

    scheduler = ProgressiveEnrichmentScheduler(AbortingFactory())
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(
        _region(REGION_1, "Main"),
        _fast_result(REGION_1, "sentence-1"),
    )

    result = scheduler.run_next(CommittingExecutor(scheduler))

    assert result.status is EnrichmentRunStatus.CANCELLED
    assert scheduler.session_sink.records_for_session("session-1") == ()


def test_close_is_immediate_cooperative_cancellation_and_rejects_more_work() -> None:
    scheduler = ProgressiveEnrichmentScheduler(WorkFactory())
    scheduler.begin_group("group-1", "session-1")
    region = _region(REGION_1, "Main")
    fast = _fast_result(REGION_1, "sentence-1")
    scheduler.enqueue(region, fast)

    result = scheduler.run_next(
        CommittingExecutor(
            scheduler,
            before_commit=lambda _correlation: scheduler.close(),
        )
    )

    assert result.status is EnrichmentRunStatus.CANCELLED
    assert scheduler.closed is True
    assert scheduler.active_correlation is None
    assert scheduler.pending_counts == (0, 0)
    assert scheduler.enqueue(region, fast) is EnrichmentEnqueueOutcome.CLOSED
    assert scheduler.run_next(CommittingExecutor(scheduler)).status is (EnrichmentRunStatus.CLOSED)


def test_close_exposes_running_correlation_to_external_cooperative_executor() -> None:
    scheduler = ProgressiveEnrichmentScheduler(WorkFactory())
    scheduler.begin_group("group-1", "session-1")
    scheduler.enqueue(
        _region(REGION_1, "Main"),
        _fast_result(REGION_1, "sentence-1"),
    )
    started = Event()
    release = Event()
    executions: list[TranslationExecutionResult] = []
    run_results = []

    class CooperativeExecutor:
        def execute(self, request, context) -> TranslationExecutionResult:
            del context
            started.set()
            assert release.wait(1.0)
            status = (
                TranslationExecutionStatus.CANCELLED
                if scheduler.is_cancelled(request.correlation)
                else TranslationExecutionStatus.PROVIDER_ERROR
            )
            result = TranslationExecutionResult(status, None, 0, 0)
            executions.append(result)
            return result

    worker = Thread(
        target=lambda: run_results.append(
            scheduler.run_next(CooperativeExecutor()),
        ),
        daemon=True,
    )
    worker.start()
    assert started.wait(1.0)
    active = scheduler.active_correlation
    assert active is not None
    assert active.capture_group_id == "group-1"

    scheduler.close()
    release.set()
    worker.join(1.0)

    assert not worker.is_alive()
    assert executions[0].status is TranslationExecutionStatus.CANCELLED
    assert run_results[0].status is EnrichmentRunStatus.CANCELLED
    assert scheduler.active_correlation is None


def test_enrichment_queue_drops_ui_only_visual_snapshot_before_worker_retains_it() -> None:
    seen_results: list[DefaultRegionTranslationResult] = []

    class RecordingFactory(WorkFactory):
        def build_stage1(self, region, fast_result, context_selection=None):
            seen_results.append(fast_result)
            return super().build_stage1(region, fast_result, context_selection)

    frame = CapturedFrame(
        width=2,
        height=2,
        stride=8,
        data=b"\x10\x20\x30\xff" * 4,
        capture_ms=1,
    )
    snapshot = SourceVisualSnapshot(
        background=frame,
        pixel_rect=PixelRect(0, 0, 2, 2),
        content_bounds=OcrBounds(0, 0, 2, 2),
        cleanup_ms=0.5,
    )
    fast = replace(
        _fast_result(REGION_1, "snapshot"),
        visual_snapshot=snapshot,
    )
    scheduler = ProgressiveEnrichmentScheduler(RecordingFactory())
    scheduler.begin_group("group-1", "session-1")

    assert scheduler.enqueue(_region(REGION_1, "Main"), fast) is (
        EnrichmentEnqueueOutcome.ENQUEUED
    )
    scheduler.run_next(CommittingExecutor(scheduler))

    assert fast.visual_snapshot is snapshot
    assert len(seen_results) == 1
    assert seen_results[0].visual_snapshot is None
