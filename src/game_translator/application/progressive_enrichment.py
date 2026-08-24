from __future__ import annotations

from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field, replace
from enum import StrEnum
from threading import RLock
from typing import Protocol

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    GuardedCommitOutcome,
    TranslationCommitOutcome,
    TranslationDatabaseSink,
)
from game_translator.application.translation_validation import (
    Stage1ValidationContext,
    Stage2ValidationContext,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
)
from game_translator.application.use_cases.translate_structured import (
    TranslationExecutionResult,
    TranslationExecutionStatus,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.profile import OcrRegion
from game_translator.domain.translation import (
    Stage1Result,
    Stage2Result,
    TranslationCorrelation,
    TranslationResult,
    TranslationStage,
)
from game_translator.domain.translation_settings import PromptProfile


class EnrichmentEnqueueOutcome(StrEnum):
    ENQUEUED = "ENQUEUED"
    DUPLICATE = "DUPLICATE"
    STALE_GROUP = "STALE_GROUP"
    CLOSED = "CLOSED"


class EnrichmentRunStatus(StrEnum):
    IDLE = "IDLE"
    BUSY = "BUSY"
    WAITING_FOR_FAST_GROUP = "WAITING_FOR_FAST_GROUP"
    CLOSED = "CLOSED"
    STAGE1_COMMITTED = "STAGE1_COMMITTED"
    STAGE2_COMMITTED = "STAGE2_COMMITTED"
    HISTORY_ONLY = "HISTORY_ONLY"
    CANCELLED = "CANCELLED"
    STALE = "STALE"
    INVALID = "INVALID"
    FAILED = "FAILED"


class SessionCommitOutcome(StrEnum):
    ADDED = "ADDED"
    DUPLICATE = "DUPLICATE"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True, slots=True)
class StructuredEnrichmentWork:
    """A prepared strict Stage 1/2 request; prompt-bearing values stay out of repr."""

    request: ChatCompletionRequest = field(repr=False)
    context: Stage1ValidationContext | Stage2ValidationContext = field(repr=False)
    context_selection: ContextSelection | None = field(default=None, repr=False)
    prompt_profile: PromptProfile | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.request, ChatCompletionRequest):
            raise TypeError("request must be ChatCompletionRequest.")
        if not isinstance(
            self.context,
            (Stage1ValidationContext, Stage2ValidationContext),
        ):
            raise TypeError("context must be a Stage 1 or Stage 2 validation context.")
        if self.request.correlation != self.context.correlation:
            raise ValueError("request and validation context correlations must match.")
        if self.context_selection is not None and not isinstance(
            self.context_selection,
            ContextSelection,
        ):
            raise TypeError("context_selection must be ContextSelection or None.")
        if (
            self.context_selection is not None
            and self.context_selection.session_id != self.correlation.session_id
        ):
            raise ValueError(
                "context_selection must match the work correlation session."
            )
        if self.prompt_profile is not None and not isinstance(
            self.prompt_profile,
            PromptProfile,
        ):
            raise TypeError("prompt_profile must be PromptProfile or None.")
        if self.request.correlation.stage is TranslationStage.STAGE_1:
            if not isinstance(self.context, Stage1ValidationContext):
                raise TypeError("STAGE_1 work requires Stage1ValidationContext.")
        elif not isinstance(self.context, Stage2ValidationContext):
            raise TypeError("STAGE_2 work requires Stage2ValidationContext.")

    @property
    def correlation(self) -> TranslationCorrelation:
        return self.request.correlation


class StructuredEnrichmentWorkFactory(Protocol):
    def build_stage1(
        self,
        region: OcrRegion,
        fast_result: DefaultRegionTranslationResult,
        context_selection: ContextSelection | None = None,
    ) -> StructuredEnrichmentWork: ...

    def build_stage2(
        self,
        stage1_work: StructuredEnrichmentWork,
        stage1_result: Stage1Result,
    ) -> StructuredEnrichmentWork | None: ...


class StructuredEnrichmentExecutor(Protocol):
    def execute(
        self,
        request: ChatCompletionRequest,
        context: Stage1ValidationContext | Stage2ValidationContext,
    ) -> TranslationExecutionResult:
        """Use the provider/runtime deadline and poll the scheduler guard.

        The scheduler owns no worker and never claims it can forcibly kill this call.
        """
        ...


class StructuredEnrichmentResultCache(Protocol):
    def lookup(self, work: StructuredEnrichmentWork) -> TranslationResult | None: ...

    def store(
        self,
        work: StructuredEnrichmentWork,
        result: TranslationResult,
    ) -> bool: ...


class EnrichmentOverlaySink(Protocol):
    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class SessionEnrichmentRecord:
    correlation: TranslationCorrelation
    result: TranslationResult = field(repr=False)
    overlay_published: bool = False


class InMemoryEnrichmentSessionSink:
    """Phase 12 validated history; this class never claims or performs DB persistence."""

    def __init__(self) -> None:
        self._lock = RLock()
        self._records: dict[TranslationCorrelation, SessionEnrichmentRecord] = {}
        self._ordered: list[TranslationCorrelation] = []

    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> SessionCommitOutcome:
        if not isinstance(correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(result, (Stage1Result, Stage2Result)):
            raise TypeError("result must be Stage1Result or Stage2Result.")
        if (correlation.stage is TranslationStage.STAGE_1) != isinstance(
            result,
            Stage1Result,
        ):
            raise ValueError("result type must match correlation stage.")
        with self._lock:
            existing = self._records.get(correlation)
            if existing is not None:
                return (
                    SessionCommitOutcome.DUPLICATE
                    if existing.result == result
                    else SessionCommitOutcome.CONFLICT
                )
            self._records[correlation] = SessionEnrichmentRecord(correlation, result)
            self._ordered.append(correlation)
            return SessionCommitOutcome.ADDED

    def mark_overlay_published(self, correlation: TranslationCorrelation) -> None:
        with self._lock:
            record = self._records.get(correlation)
            if record is None:
                raise KeyError("validated enrichment record does not exist")
            if not record.overlay_published:
                self._records[correlation] = replace(record, overlay_published=True)

    def contains(self, correlation: TranslationCorrelation) -> bool:
        if not isinstance(correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        with self._lock:
            return correlation in self._records

    def records_for_session(self, session_id: str) -> tuple[SessionEnrichmentRecord, ...]:
        session = _required_text(session_id, "session_id")
        with self._lock:
            return tuple(
                self._records[correlation]
                for correlation in self._ordered
                if correlation.session_id == session
            )

    def clear_session(self, session_id: str) -> None:
        session = _required_text(session_id, "session_id")
        with self._lock:
            retained = [
                correlation for correlation in self._ordered if correlation.session_id != session
            ]
            removed = set(self._ordered).difference(retained)
            for correlation in removed:
                del self._records[correlation]
            self._ordered = retained


@dataclass(frozen=True, slots=True)
class EnrichmentRunResult:
    status: EnrichmentRunStatus
    stage: TranslationStage | None = None
    correlation: TranslationCorrelation | None = None
    error_type: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, EnrichmentRunStatus):
            raise TypeError("status must be EnrichmentRunStatus.")
        if self.stage is not None and not isinstance(self.stage, TranslationStage):
            raise TypeError("stage must be TranslationStage or None.")
        if self.correlation is not None and not isinstance(
            self.correlation,
            TranslationCorrelation,
        ):
            raise TypeError("correlation must be TranslationCorrelation or None.")
        if self.error_type is not None and (
            not isinstance(self.error_type, str) or not self.error_type.isidentifier()
        ):
            raise ValueError("error_type must be a safe exception class name or None.")


@dataclass(frozen=True, slots=True)
class _PendingStage1:
    region: OcrRegion
    fast_result: DefaultRegionTranslationResult = field(repr=False)
    context_selection: ContextSelection | None = field(default=None, repr=False)


class ProgressiveEnrichmentScheduler:
    """Single-worker Stage1-first scheduler and TranslateStructured guard/commit sink."""

    def __init__(
        self,
        work_factory: StructuredEnrichmentWorkFactory,
        *,
        session_sink: InMemoryEnrichmentSessionSink | None = None,
        database_sink: TranslationDatabaseSink | None = None,
        overlay_sink: EnrichmentOverlaySink | None = None,
        result_cache: StructuredEnrichmentResultCache | None = None,
    ) -> None:
        if not callable(getattr(work_factory, "build_stage1", None)) or not callable(
            getattr(work_factory, "build_stage2", None)
        ):
            raise TypeError("work_factory must build Stage 1 and Stage 2 work.")
        if overlay_sink is not None and not callable(getattr(overlay_sink, "commit", None)):
            raise TypeError("overlay_sink must provide commit or be None.")
        if database_sink is not None and not callable(
            getattr(database_sink, "commit", None)
        ):
            raise TypeError("database_sink must provide commit or be None.")
        if result_cache is not None and (
            not callable(getattr(result_cache, "lookup", None))
            or not callable(getattr(result_cache, "store", None))
        ):
            raise TypeError("result_cache must provide lookup/store or be None.")
        self._work_factory = work_factory
        self._session_sink = session_sink or InMemoryEnrichmentSessionSink()
        self._database_sink = database_sink
        self._overlay_sink = overlay_sink
        self._result_cache = result_cache
        self._lock = RLock()
        self._active_group_id: str | None = None
        self._active_session_id: str | None = None
        self._pending_stage1: deque[_PendingStage1] = deque()
        self._pending_stage2: deque[StructuredEnrichmentWork] = deque()
        self._seen_stage1: set[tuple[str, str]] = set()
        self._seen_stage2: set[tuple[object, ...]] = set()
        self._stage2_origins: dict[
            TranslationCorrelation,
            TranslationCorrelation,
        ] = {}
        self._cancelled_request_ids: set[str] = set()
        self._running = False
        self._running_correlation: TranslationCorrelation | None = None
        self._fast_group_sealed = False
        self._closed = False

    @property
    def session_sink(self) -> InMemoryEnrichmentSessionSink:
        return self._session_sink

    @property
    def pending_counts(self) -> tuple[int, int]:
        with self._lock:
            return len(self._pending_stage1), len(self._pending_stage2)

    @property
    def active_correlation(self) -> TranslationCorrelation | None:
        """Return the cooperative cancellation target; no worker is owned here."""

        with self._lock:
            return self._running_correlation

    @property
    def active_group_id(self) -> str | None:
        with self._lock:
            return self._active_group_id

    @property
    def fast_group_sealed(self) -> bool:
        with self._lock:
            return self._fast_group_sealed

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def begin_group(self, capture_group_id: str, session_id: str) -> None:
        group = _required_text(capture_group_id, "capture_group_id")
        session = _required_text(session_id, "session_id")
        with self._lock:
            if self._closed:
                raise RuntimeError("Progressive enrichment scheduler is closed.")
            if self._active_group_id == group and self._active_session_id == session:
                return
            self._active_group_id = group
            self._active_session_id = session
            self._pending_stage1.clear()
            self._pending_stage2.clear()
            self._fast_group_sealed = False
            self._seen_stage1.clear()
            self._seen_stage2.clear()

    def seal_group(self, capture_group_id: str) -> bool:
        group = _required_text(capture_group_id, "capture_group_id")
        with self._lock:
            if self._closed or self._active_group_id != group:
                return False
            self._fast_group_sealed = True
            return True

    def abort_group(self, capture_group_id: str) -> bool:
        """Drop pending work and cooperatively cancel running work for one group."""

        group = _required_text(capture_group_id, "capture_group_id")
        with self._lock:
            if self._closed or self._active_group_id != group:
                return False
            self._pending_stage1.clear()
            self._pending_stage2.clear()
            if (
                self._running_correlation is not None
                and self._running_correlation.capture_group_id == group
            ):
                self._cancelled_request_ids.add(
                    self._running_correlation.request_id,
                )
            self._active_group_id = None
            self._active_session_id = None
            self._fast_group_sealed = False
            return True

    def close(self) -> None:
        """Cooperatively cancel work and return immediately; no thread is joined here."""

        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._pending_stage1.clear()
            self._pending_stage2.clear()
            if self._running_correlation is not None:
                self._cancelled_request_ids.add(
                    self._running_correlation.request_id,
                )
            self._active_group_id = None
            self._active_session_id = None
            self._fast_group_sealed = False

    def enqueue(
        self,
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
        context_selection: ContextSelection | None = None,
    ) -> EnrichmentEnqueueOutcome:
        if not isinstance(region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if not isinstance(result, DefaultRegionTranslationResult):
            raise TypeError("result must be DefaultRegionTranslationResult.")
        if context_selection is not None and not isinstance(
            context_selection,
            ContextSelection,
        ):
            raise TypeError("context_selection must be ContextSelection or None.")
        if (
            context_selection is not None
            and context_selection.session_id != result.correlation.session_id
        ):
            raise ValueError("context_selection must match the fast-result session.")
        if result.status is not DefaultRegionTranslationStatus.SUCCEEDED:
            raise ValueError("only successful fast translations can be enriched.")
        correlated_region = result.correlation.regions[0]
        if correlated_region.region_id != region.id:
            raise ValueError("fast result correlation does not match the Region.")
        group = result.correlation.capture_group_id
        session = result.correlation.session_id
        key = (session, correlated_region.sentence_id)
        with self._lock:
            if self._closed:
                return EnrichmentEnqueueOutcome.CLOSED
            if self._active_group_id is None:
                return EnrichmentEnqueueOutcome.STALE_GROUP
            if self._active_group_id != group or self._active_session_id != session:
                return EnrichmentEnqueueOutcome.STALE_GROUP
            if key in self._seen_stage1:
                return EnrichmentEnqueueOutcome.DUPLICATE
            self._seen_stage1.add(key)
            fast_result = (
                replace(result, visual_snapshot=None)
                if result.visual_snapshot is not None
                else result
            )
            self._pending_stage1.append(
                _PendingStage1(region, fast_result, context_selection)
            )
            return EnrichmentEnqueueOutcome.ENQUEUED

    def cancel(self, correlation: TranslationCorrelation) -> None:
        if not isinstance(correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        with self._lock:
            self._cancelled_request_ids.add(correlation.request_id)

    def run_next(
        self,
        executor: StructuredEnrichmentExecutor,
        *,
        expected_group_id: str | None = None,
    ) -> EnrichmentRunResult:
        if not callable(getattr(executor, "execute", None)):
            raise TypeError("executor must provide execute.")
        if expected_group_id is not None:
            expected_group_id = _required_text(
                expected_group_id,
                "expected_group_id",
            )
        pending: _PendingStage1 | None = None
        work: StructuredEnrichmentWork | None = None
        with self._lock:
            if self._closed:
                return EnrichmentRunResult(EnrichmentRunStatus.CLOSED)
            if (
                expected_group_id is not None
                and self._active_group_id != expected_group_id
            ):
                return EnrichmentRunResult(EnrichmentRunStatus.IDLE)
            if self._running:
                return EnrichmentRunResult(EnrichmentRunStatus.BUSY)
            if self._pending_stage1:
                pending = self._pending_stage1.popleft()
                stage = TranslationStage.STAGE_1
            elif self._pending_stage2:
                if not self._fast_group_sealed:
                    return EnrichmentRunResult(
                        EnrichmentRunStatus.WAITING_FOR_FAST_GROUP,
                    )
                work = self._pending_stage2.popleft()
                stage = TranslationStage.STAGE_2
                self._running_correlation = work.correlation
            else:
                return EnrichmentRunResult(EnrichmentRunStatus.IDLE)
            self._running = True

        try:
            if pending is not None:
                work = (
                    self._work_factory.build_stage1(
                        pending.region,
                        pending.fast_result,
                    )
                    if pending.context_selection is None
                    else self._work_factory.build_stage1(
                        pending.region,
                        pending.fast_result,
                        pending.context_selection,
                    )
                )
                if not isinstance(work, StructuredEnrichmentWork):
                    raise TypeError("build_stage1 must return StructuredEnrichmentWork.")
                self._validate_stage1_lineage(pending, work)
                with self._lock:
                    self._running_correlation = work.correlation
                    if self._closed or self._active_group_id is None:
                        self._cancelled_request_ids.add(work.correlation.request_id)
            if work is None:
                raise AssertionError("scheduled enrichment work is missing")
            cached_result: TranslationResult | None = None
            if self._result_cache is not None:
                try:
                    cached_result = self._result_cache.lookup(work)
                except Exception:
                    cached_result = None
            if cached_result is None:
                execution = executor.execute(work.request, work.context)
            else:
                execution = self._commit_cached_result(work, cached_result)
            if not isinstance(execution, TranslationExecutionResult):
                raise TypeError("executor must return TranslationExecutionResult.")
            if (
                cached_result is None
                and self._result_cache is not None
                and execution.result is not None
                and execution.status
                in {
                    TranslationExecutionStatus.COMMITTED,
                    TranslationExecutionStatus.DATABASE_ONLY,
                }
            ):
                with suppress(Exception):
                    self._result_cache.store(work, execution.result)
            stage2_error_type: str | None = None
            try:
                self._schedule_stage2_after_success(work, execution)
            except Exception as error:
                stage2_error_type = _safe_error_type(error)
            public_result = self._public_result(work, execution)
            if stage2_error_type is not None:
                public_result = replace(
                    public_result,
                    error_type=stage2_error_type,
                )
            return public_result
        except Exception as error:
            return EnrichmentRunResult(
                EnrichmentRunStatus.FAILED,
                stage=stage,
                correlation=None if work is None else work.correlation,
                error_type=_safe_error_type(error),
            )
        finally:
            with self._lock:
                self._running = False
                self._running_correlation = None

    def _commit_cached_result(
        self,
        work: StructuredEnrichmentWork,
        result: TranslationResult,
    ) -> TranslationExecutionResult:
        guarded = self.commit_if_current(
            work.correlation,
            lambda overlay_allowed: self.commit(
                work.correlation,
                result,
                overlay_allowed=overlay_allowed,
            ),
        )
        status = {
            GuardedCommitOutcome.COMMITTED: TranslationExecutionStatus.COMMITTED,
            GuardedCommitOutcome.DATABASE_ONLY: (
                TranslationExecutionStatus.DATABASE_ONLY
            ),
            GuardedCommitOutcome.CANCELLED: TranslationExecutionStatus.CANCELLED,
            GuardedCommitOutcome.STALE: TranslationExecutionStatus.STALE,
            GuardedCommitOutcome.COMMIT_FAILED: (
                TranslationExecutionStatus.COMMIT_FAILED
            ),
        }[guarded]
        committed = (
            result
            if status
            in {
                TranslationExecutionStatus.COMMITTED,
                TranslationExecutionStatus.DATABASE_ONLY,
            }
            else None
        )
        return TranslationExecutionResult(status, committed, 0, 0)

    def is_cancelled(self, correlation: TranslationCorrelation) -> bool:
        with self._lock:
            return self._closed or correlation.request_id in self._cancelled_request_ids

    def is_stage1_current(self, correlation: TranslationCorrelation) -> bool:
        with self._lock:
            return (
                not self._closed
                and correlation.capture_group_id == self._active_group_id
                and correlation.session_id == self._active_session_id
            )

    def is_stage2_correlation_valid(
        self,
        correlation: TranslationCorrelation,
    ) -> bool:
        if correlation.stage is not TranslationStage.STAGE_2:
            return False
        with self._lock:
            if self._closed:
                return False
            stage1_correlation = self._stage2_origins.get(correlation)
        if stage1_correlation is None:
            return False
        return self._session_sink.contains(stage1_correlation)

    def is_overlay_current(self, correlation: TranslationCorrelation) -> bool:
        with self._lock:
            return (
                not self._closed
                and correlation.capture_group_id == self._active_group_id
                and correlation.session_id == self._active_session_id
            )

    def commit_if_current(
        self,
        correlation: TranslationCorrelation,
        commit: Callable[[bool], TranslationCommitOutcome],
    ) -> GuardedCommitOutcome:
        if not callable(commit):
            raise TypeError("commit must be callable.")
        with self._lock:
            if self.is_cancelled(correlation):
                return GuardedCommitOutcome.CANCELLED
            if correlation.stage is TranslationStage.STAGE_1 and not self.is_stage1_current(
                correlation
            ):
                return GuardedCommitOutcome.STALE
            if (
                correlation.stage is TranslationStage.STAGE_2
                and not self.is_stage2_correlation_valid(correlation)
            ):
                return GuardedCommitOutcome.STALE
            outcome = commit(self.is_overlay_current(correlation))
            if not isinstance(outcome, TranslationCommitOutcome):
                raise TypeError("commit sink returned an invalid outcome.")
            return {
                TranslationCommitOutcome.COMMITTED: GuardedCommitOutcome.COMMITTED,
                TranslationCommitOutcome.DATABASE_ONLY: GuardedCommitOutcome.DATABASE_ONLY,
                TranslationCommitOutcome.FAILED: GuardedCommitOutcome.COMMIT_FAILED,
            }[outcome]

    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
        *,
        overlay_allowed: bool,
    ) -> TranslationCommitOutcome:
        if not isinstance(overlay_allowed, bool):
            raise TypeError("overlay_allowed must be a boolean.")
        if self._database_sink is not None:
            try:
                self._database_sink.commit(correlation, result)
            except Exception:
                return TranslationCommitOutcome.FAILED
        stored = self._session_sink.commit(correlation, result)
        if stored is SessionCommitOutcome.CONFLICT:
            return TranslationCommitOutcome.FAILED
        if stored is SessionCommitOutcome.DUPLICATE or not overlay_allowed:
            # TranslateStructured's existing no-overlay branch is named DATABASE_ONLY.
            # Phase 13 has already made the durable commit before reaching this branch.
            return TranslationCommitOutcome.DATABASE_ONLY
        if self._overlay_sink is not None:
            try:
                self._overlay_sink.commit(correlation, result)
            except Exception:
                return TranslationCommitOutcome.DATABASE_ONLY
            self._session_sink.mark_overlay_published(correlation)
        return TranslationCommitOutcome.COMMITTED

    def _validate_stage1_lineage(
        self,
        pending: _PendingStage1,
        work: StructuredEnrichmentWork,
    ) -> None:
        if work.correlation.stage is not TranslationStage.STAGE_1:
            raise ValueError("build_stage1 must create STAGE_1 work.")
        fast = pending.fast_result.correlation
        if (
            work.correlation.capture_group_id != fast.capture_group_id
            or work.correlation.session_id != fast.session_id
        ):
            raise ValueError("Stage 1 work must preserve capture group and session.")
        expected_lineage = tuple((region.region_id, region.sentence_id) for region in fast.regions)
        actual_lineage = tuple(
            (region.region_id, region.sentence_id) for region in work.correlation.regions
        )
        if actual_lineage != expected_lineage:
            raise ValueError("Stage 1 work must preserve Region/sentence lineage.")

    def _schedule_stage2_after_success(
        self,
        work: StructuredEnrichmentWork,
        execution: TranslationExecutionResult,
    ) -> None:
        if work.correlation.stage is not TranslationStage.STAGE_1 or not isinstance(
            execution.result,
            Stage1Result,
        ):
            return
        if execution.status not in {
            TranslationExecutionStatus.COMMITTED,
            TranslationExecutionStatus.DATABASE_ONLY,
        }:
            return
        stage2 = self._work_factory.build_stage2(work, execution.result)
        if stage2 is None:
            return
        if not isinstance(stage2, StructuredEnrichmentWork):
            raise TypeError("build_stage2 must return StructuredEnrichmentWork or None.")
        if stage2.correlation.stage is not TranslationStage.STAGE_2:
            raise ValueError("build_stage2 must create STAGE_2 work.")
        if not isinstance(stage2.context, Stage2ValidationContext):
            raise TypeError("Stage 2 work requires Stage2ValidationContext.")
        if (
            stage2.context.stage1_correlation != work.correlation
            or stage2.context.stage1 != execution.result
        ):
            raise ValueError("Stage 2 work must preserve the validated Stage 1 result.")
        lineage_key = _stage2_lineage_key(stage2.correlation)
        with self._lock:
            if not self.is_stage1_current(work.correlation):
                return
            if lineage_key in self._seen_stage2:
                return
            self._seen_stage2.add(lineage_key)
            self._stage2_origins[stage2.correlation] = work.correlation
            self._pending_stage2.append(stage2)

    @staticmethod
    def _public_result(
        work: StructuredEnrichmentWork,
        execution: TranslationExecutionResult,
    ) -> EnrichmentRunResult:
        if execution.status is TranslationExecutionStatus.COMMITTED:
            status = (
                EnrichmentRunStatus.STAGE1_COMMITTED
                if work.correlation.stage is TranslationStage.STAGE_1
                else EnrichmentRunStatus.STAGE2_COMMITTED
            )
        else:
            status = {
                TranslationExecutionStatus.DATABASE_ONLY: EnrichmentRunStatus.HISTORY_ONLY,
                TranslationExecutionStatus.CANCELLED: EnrichmentRunStatus.CANCELLED,
                TranslationExecutionStatus.STALE: EnrichmentRunStatus.STALE,
                TranslationExecutionStatus.INVALID: EnrichmentRunStatus.INVALID,
                TranslationExecutionStatus.CORRELATION_ERROR: EnrichmentRunStatus.FAILED,
                TranslationExecutionStatus.PROVIDER_ERROR: EnrichmentRunStatus.FAILED,
                TranslationExecutionStatus.COMMIT_FAILED: EnrichmentRunStatus.FAILED,
            }[execution.status]
        return EnrichmentRunResult(
            status,
            stage=work.correlation.stage,
            correlation=work.correlation,
        )


def _stage2_lineage_key(correlation: TranslationCorrelation) -> tuple[object, ...]:
    return (
        correlation.session_id,
        *(
            (region.region_id, region.sentence_id, region.item_ids)
            for region in correlation.regions
        ),
    )


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string.")
    if not value or value != value.strip():
        raise ValueError(f"{field_name} must be non-empty without surrounding whitespace.")
    return value


def _safe_error_type(error: BaseException) -> str:
    error_type = type(error).__name__
    return error_type if error_type.isidentifier() else "Exception"


__all__ = [
    "EnrichmentEnqueueOutcome",
    "EnrichmentRunResult",
    "EnrichmentRunStatus",
    "InMemoryEnrichmentSessionSink",
    "ProgressiveEnrichmentScheduler",
    "SessionCommitOutcome",
    "SessionEnrichmentRecord",
    "StructuredEnrichmentExecutor",
    "StructuredEnrichmentWork",
    "StructuredEnrichmentWorkFactory",
]
