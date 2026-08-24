from __future__ import annotations

import math
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from threading import RLock
from time import perf_counter_ns
from typing import Protocol
from uuid import uuid4

from game_translator.application.auto_translation import DetectedRegionText
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationPreviewSink,
    DefaultRegionTranslationRequest,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    TranslateDefaultRegion,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.glossary import GlossarySnapshot
from game_translator.domain.models import GameWindow
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)


class ProfileTranslationScope(StrEnum):
    DEFAULT = "DEFAULT"
    DEFAULT_AND_ADDITIONAL = "DEFAULT_AND_ADDITIONAL"
    ALL_ENABLED = "ALL_ENABLED"
    SELECTED = "SELECTED"


class ProfileTranslationStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    STALE = "STALE"


class ProfileTranslationCommitOutcome(StrEnum):
    COMMITTED = "COMMITTED"
    CANCELLED = "CANCELLED"
    STALE = "STALE"


@dataclass(frozen=True, slots=True)
class ProfileTranslationGeneration:
    capture_group_id: str
    generation: int

    def __post_init__(self) -> None:
        if not isinstance(self.capture_group_id, str) or not self.capture_group_id:
            raise ValueError("capture_group_id must be non-empty.")
        if isinstance(self.generation, bool) or not isinstance(self.generation, int):
            raise TypeError("generation must be an integer.")
        if self.generation < 1:
            raise ValueError("generation must be positive.")


class ProfileTranslationLifecycle:
    """Generation guard for one shared Profile translation coordinator.

    New executions, explicit cancellation, and fast-result commit all cross the same
    lock. External target checks are evaluated inside that boundary, but callers must
    still route user cancellation through ``cancel_active`` for atomic invalidation.
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._generation = 0
        self._active: ProfileTranslationGeneration | None = None
        self._cancelled = False
        self._closed = False

    @property
    def active_group_id(self) -> str | None:
        with self._lock:
            return None if self._active is None else self._active.capture_group_id

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def begin_group(self, capture_group_id: str) -> ProfileTranslationGeneration:
        if not isinstance(capture_group_id, str) or not capture_group_id:
            raise ValueError("capture_group_id must be non-empty.")
        with self._lock:
            if self._closed:
                raise RuntimeError("Profile translation lifecycle is closed.")
            self._generation += 1
            token = ProfileTranslationGeneration(capture_group_id, self._generation)
            self._active = token
            self._cancelled = False
            return token

    def cancel_active(self) -> str | None:
        with self._lock:
            if self._active is None:
                return None
            self._cancelled = True
            return self._active.capture_group_id

    def cancel(self, token: ProfileTranslationGeneration) -> bool:
        self._require_token(token)
        with self._lock:
            if self._active != token:
                return False
            self._cancelled = True
            return True

    def invalidate(self, token: ProfileTranslationGeneration) -> None:
        self._require_token(token)
        with self._lock:
            if self._active == token:
                self._active = None
                self._cancelled = False

    def close(self) -> str | None:
        with self._lock:
            if self._closed:
                return None if self._active is None else self._active.capture_group_id
            self._closed = True
            self._cancelled = True
            return None if self._active is None else self._active.capture_group_id

    def is_cancelled(self, token: ProfileTranslationGeneration) -> bool:
        self._require_token(token)
        with self._lock:
            return self._closed or (self._active == token and self._cancelled)

    def is_current(self, token: ProfileTranslationGeneration) -> bool:
        self._require_token(token)
        with self._lock:
            return not self._closed and self._active == token and not self._cancelled

    def commit_if_current(
        self,
        token: ProfileTranslationGeneration,
        *,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[], bool],
        commit: Callable[[], None],
    ) -> ProfileTranslationCommitOutcome:
        self._require_token(token)
        if not callable(is_cancelled) or not callable(is_current) or not callable(commit):
            raise TypeError("commit guard callbacks must be callable.")
        with self._lock:
            if self._closed or (self._active == token and self._cancelled):
                return ProfileTranslationCommitOutcome.CANCELLED
            if self._active != token:
                return ProfileTranslationCommitOutcome.STALE
            if _checked_bool(is_cancelled(), "is_cancelled"):
                self._cancelled = True
                return ProfileTranslationCommitOutcome.CANCELLED
            if not _checked_bool(is_current(), "is_current"):
                self._active = None
                self._cancelled = False
                return ProfileTranslationCommitOutcome.STALE
            if self._closed or (self._active == token and self._cancelled):
                return ProfileTranslationCommitOutcome.CANCELLED
            if self._active != token:
                return ProfileTranslationCommitOutcome.STALE
            commit()
            return ProfileTranslationCommitOutcome.COMMITTED

    @staticmethod
    def _require_token(token: object) -> None:
        if not isinstance(token, ProfileTranslationGeneration):
            raise TypeError("token must be ProfileTranslationGeneration.")


@dataclass(frozen=True, slots=True)
class ProfileTranslationRequest:
    window: GameWindow
    profile: GameProfile
    session_id: str
    scope: ProfileTranslationScope
    selected_region_id: str | None = None
    glossary_snapshot: GlossarySnapshot | None = None
    context_selections: tuple[tuple[str, ContextSelection], ...] = ()
    detected_texts: tuple[tuple[str, DetectedRegionText], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.window, GameWindow):
            raise TypeError("window must be GameWindow.")
        if not isinstance(self.profile, GameProfile):
            raise TypeError("profile must be GameProfile.")
        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise ValueError("session_id must be non-empty.")
        if not isinstance(self.scope, ProfileTranslationScope):
            raise TypeError("scope must be ProfileTranslationScope.")
        if self.scope is ProfileTranslationScope.SELECTED:
            if not isinstance(self.selected_region_id, str):
                raise ValueError("SELECTED scope requires selected_region_id.")
            region = self.profile.region(self.selected_region_id)
            if region is None or not region.enabled:
                raise ValueError("selected_region_id must identify an enabled Region.")
        elif self.selected_region_id is not None:
            raise ValueError("selected_region_id is only valid for SELECTED scope.")
        if self.glossary_snapshot is not None and not isinstance(
            self.glossary_snapshot,
            GlossarySnapshot,
        ):
            raise TypeError("glossary_snapshot must be GlossarySnapshot or None.")
        if (
            self.glossary_snapshot is not None
            and self.glossary_snapshot.profile_id != self.profile.id
        ):
            raise ValueError("glossary_snapshot must belong to the request Profile.")
        if not isinstance(self.context_selections, tuple) or any(
            not isinstance(item, tuple)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], ContextSelection)
            for item in self.context_selections
        ):
            raise TypeError("context_selections must contain (region_id, ContextSelection) pairs.")
        context_region_ids = tuple(item[0] for item in self.context_selections)
        if len(context_region_ids) != len(set(context_region_ids)):
            raise ValueError("context_selections Region IDs must be unique.")
        if any(self.profile.region(region_id) is None for region_id in context_region_ids):
            raise ValueError("context_selections must belong to the request Profile.")
        if any(
            selection.profile_id != self.profile.id or selection.session_id != self.session_id
            for _, selection in self.context_selections
        ):
            raise ValueError("context_selections must match the request Profile and session.")
        if not isinstance(self.detected_texts, tuple) or any(
            not isinstance(item, tuple)
            or len(item) != 2
            or not isinstance(item[0], str)
            or not isinstance(item[1], DetectedRegionText)
            for item in self.detected_texts
        ):
            raise TypeError("detected_texts must contain (region_id, DetectedRegionText) pairs.")
        detected_region_ids = tuple(item[0] for item in self.detected_texts)
        if len(detected_region_ids) != len(set(detected_region_ids)):
            raise ValueError("detected_texts Region IDs must be unique.")
        if any(self.profile.region(region_id) is None for region_id in detected_region_ids):
            raise ValueError("detected_texts must belong to the request Profile.")


@dataclass(frozen=True, slots=True)
class ProfileRegionTranslation:
    region: OcrRegion
    result: DefaultRegionTranslationResult

    def __post_init__(self) -> None:
        if not isinstance(self.region, OcrRegion):
            raise TypeError("region must be OcrRegion.")
        if not isinstance(self.result, DefaultRegionTranslationResult):
            raise TypeError("result must be DefaultRegionTranslationResult.")
        correlated_region = self.result.correlation.regions[0].region_id
        if correlated_region != self.region.id:
            raise ValueError("result correlation does not match the Region.")


@dataclass(frozen=True, slots=True)
class ProfileTranslationResult:
    status: ProfileTranslationStatus
    capture_group_id: str
    regions: tuple[ProfileRegionTranslation, ...]
    total_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.status, ProfileTranslationStatus):
            raise TypeError("status must be ProfileTranslationStatus.")
        if not isinstance(self.capture_group_id, str) or not self.capture_group_id:
            raise ValueError("capture_group_id must be non-empty.")
        if not isinstance(self.regions, tuple) or any(
            not isinstance(item, ProfileRegionTranslation) for item in self.regions
        ):
            raise TypeError("regions must contain ProfileRegionTranslation values.")
        if isinstance(self.total_ms, bool) or not isinstance(self.total_ms, (int, float)):
            raise TypeError("total_ms must be a number.")
        total_ms = float(self.total_ms)
        if not math.isfinite(total_ms) or total_ms < 0:
            raise ValueError("total_ms must be finite and non-negative.")
        object.__setattr__(self, "total_ms", total_ms)


class ProfileTranslationProgressSink(Protocol):
    def started(self, capture_group_id: str) -> None: ...

    def preview(
        self,
        region: OcrRegion,
        preview: DefaultRegionTranslationPreview,
    ) -> None: ...

    def clear(self, correlation: TranslationCorrelation) -> None: ...

    def commit(
        self,
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
    ) -> None: ...

    def failed(
        self,
        region: OcrRegion,
        status: DefaultRegionTranslationStatus,
    ) -> None: ...


class EnrichmentQueue(Protocol):
    def begin_group(self, capture_group_id: str, session_id: str) -> object: ...

    def enqueue(
        self,
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
        context_selection: ContextSelection | None = None,
    ) -> object: ...

    def seal_group(self, capture_group_id: str) -> bool: ...

    def abort_group(self, capture_group_id: str) -> bool: ...

    def close(self) -> None: ...


ContextSelector = Callable[[OcrRegion], ContextSelection | None]
ContextRecorder = Callable[
    [OcrRegion, DefaultRegionTranslationResult, ContextSelection | None],
    None,
]
FastPersistenceRecorder = Callable[
    [OcrRegion, DefaultRegionTranslationResult, ContextSelection | None],
    bool,
]


class _ContextSelectionFailure(RuntimeError):
    pass


class _RegionPreviewSink(DefaultRegionTranslationPreviewSink):
    def __init__(
        self,
        region: OcrRegion,
        delegate: ProfileTranslationProgressSink | None,
    ) -> None:
        self._region = region
        self._delegate = delegate

    def update(self, preview: DefaultRegionTranslationPreview) -> None:
        if self._delegate is not None:
            self._delegate.preview(self._region, preview)

    def clear(self, correlation: TranslationCorrelation) -> None:
        if self._delegate is not None:
            self._delegate.clear(correlation)


class TranslateProfileRegions:
    """Translate a stable Profile Region snapshot in user-visible priority order."""

    def __init__(
        self,
        translate_region: TranslateDefaultRegion,
        *,
        id_factory: Callable[[], object] = uuid4,
        perf_counter_ns: Callable[[], int] = perf_counter_ns,
        lifecycle: ProfileTranslationLifecycle | None = None,
    ) -> None:
        if not isinstance(translate_region, TranslateDefaultRegion):
            raise TypeError("translate_region must be TranslateDefaultRegion.")
        if not callable(id_factory) or not callable(perf_counter_ns):
            raise TypeError("id_factory and perf_counter_ns must be callable.")
        self._translate_region = translate_region
        self._id_factory = id_factory
        self._perf_counter_ns = perf_counter_ns
        if lifecycle is not None and not isinstance(
            lifecycle,
            ProfileTranslationLifecycle,
        ):
            raise TypeError("lifecycle must be ProfileTranslationLifecycle or None.")
        self._lifecycle = lifecycle or ProfileTranslationLifecycle()
        self._queue_lock = RLock()
        self._active_queue_group_id: str | None = None
        self._active_enrichment_queue: EnrichmentQueue | None = None

    @property
    def lifecycle(self) -> ProfileTranslationLifecycle:
        return self._lifecycle

    def cancel_active(self) -> bool:
        """Atomically invalidate the active fast group and abort queued enrichment."""

        group_id = self._lifecycle.cancel_active()
        if group_id is None:
            return False
        queue = self._queue_for_group(group_id)
        if queue is not None:
            with suppress(Exception):
                queue.abort_group(group_id)
        return True

    def close(self) -> None:
        """Cooperatively cancel active work; the injected queue remains caller-owned."""

        group_id = self._lifecycle.close()
        queue = None if group_id is None else self._queue_for_group(group_id)
        if queue is not None:
            with suppress(Exception):
                queue.abort_group(group_id)

    def execute(
        self,
        request: ProfileTranslationRequest,
        *,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[str], bool],
        progress_sink: ProfileTranslationProgressSink | None = None,
        enrichment_queue: EnrichmentQueue | None = None,
        context_selector: ContextSelector | None = None,
        context_recorder: ContextRecorder | None = None,
        fast_persistence_recorder: FastPersistenceRecorder | None = None,
    ) -> ProfileTranslationResult:
        if not isinstance(request, ProfileTranslationRequest):
            raise TypeError("request must be ProfileTranslationRequest.")
        if not callable(is_cancelled) or not callable(is_current):
            raise TypeError("is_cancelled and is_current must be callable.")
        if context_selector is not None and not callable(context_selector):
            raise TypeError("context_selector must be callable or None.")
        if context_recorder is not None and not callable(context_recorder):
            raise TypeError("context_recorder must be callable or None.")
        if fast_persistence_recorder is not None and not callable(
            fast_persistence_recorder
        ):
            raise TypeError("fast_persistence_recorder must be callable or None.")
        started_ns = self._perf_counter_ns()
        capture_group_id = self._new_id()
        generation = self._lifecycle.begin_group(capture_group_id)
        if progress_sink is not None:
            started = getattr(progress_sink, "started", None)
            if callable(started):
                started(capture_group_id)
        completed: list[ProfileRegionTranslation] = []
        enrichment_group_started = False
        enrichment_available = enrichment_queue is not None

        def overall(status: ProfileTranslationStatus) -> ProfileTranslationResult:
            self._finalize_enrichment_group(
                enrichment_queue,
                capture_group_id,
                status,
                group_started=enrichment_group_started,
            )
            return ProfileTranslationResult(
                status,
                capture_group_id,
                tuple(completed),
                (self._perf_counter_ns() - started_ns) / 1_000_000,
            )

        if _checked_bool(is_cancelled(), "is_cancelled"):
            self._lifecycle.cancel(generation)
            return overall(ProfileTranslationStatus.CANCELLED)
        if not _checked_bool(is_current(capture_group_id), "is_current"):
            self._lifecycle.invalidate(generation)
            return overall(ProfileTranslationStatus.STALE)

        if enrichment_queue is not None:
            try:
                enrichment_queue.begin_group(capture_group_id, request.session_id)
                enrichment_group_started = True
                self._set_active_queue(
                    capture_group_id,
                    enrichment_queue,
                )
            except Exception:
                enrichment_available = False

        for region in _selected_regions(request):
            if self._lifecycle.is_cancelled(generation) or _checked_bool(
                is_cancelled(),
                "is_cancelled",
            ):
                self._lifecycle.cancel(generation)
                return overall(ProfileTranslationStatus.CANCELLED)
            if not self._lifecycle.is_current(generation) or not _checked_bool(
                is_current(capture_group_id),
                "is_current",
            ):
                self._lifecycle.invalidate(generation)
                return overall(ProfileTranslationStatus.STALE)
            correlation = TranslationCorrelation(
                request_id=self._new_id(),
                capture_group_id=capture_group_id,
                session_id=request.session_id,
                stage=TranslationStage.STAGE_1,
                regions=(
                    RegionSentenceCorrelation(
                        region_id=region.id,
                        sentence_id=self._new_id(),
                    ),
                ),
            )
            try:
                context_selection = _context_for_region(
                    request,
                    region,
                    context_selector,
                )
            except _ContextSelectionFailure:
                if self._lifecycle.is_cancelled(generation) or _checked_bool(
                    is_cancelled(),
                    "is_cancelled",
                ):
                    self._lifecycle.cancel(generation)
                    return overall(ProfileTranslationStatus.CANCELLED)
                if not self._lifecycle.is_current(generation) or not _checked_bool(
                    is_current(capture_group_id),
                    "is_current",
                ):
                    self._lifecycle.invalidate(generation)
                    return overall(ProfileTranslationStatus.STALE)
                return overall(_failed_status(completed))
            result = self._translate_region.execute(
                DefaultRegionTranslationRequest(
                    window=request.window,
                    region=region.rect,
                    correlation=correlation,
                    ocr_options=region.ocr_options,
                    glossary_snapshot=request.glossary_snapshot,
                    context_selection=context_selection,
                    text_source=region.text_source,
                    melon_ds_endpoint=request.profile.melon_ds_endpoint,
                    detected_text=next(
                        (
                            detected
                            for detected_region_id, detected in request.detected_texts
                            if detected_region_id == region.id
                        ),
                        None,
                    ),
                ),
                is_cancelled=lambda: (
                    self._lifecycle.is_cancelled(generation)
                    or _checked_bool(is_cancelled(), "is_cancelled")
                ),
                is_current=lambda _correlation: _checked_bool(
                    self._lifecycle.is_current(generation) and is_current(capture_group_id),
                    "is_current",
                ),
                preview_sink=_RegionPreviewSink(region, progress_sink),
            )
            if result.correlation != correlation:
                if progress_sink is not None:
                    progress_sink.clear(correlation)
                result = DefaultRegionTranslationResult(
                    status=DefaultRegionTranslationStatus.CORRELATION_ERROR,
                    correlation=correlation,
                    source_text=None,
                    translation=None,
                    mean_confidence=None,
                    glossary_selection=None,
                    timings=result.timings,
                    error_type="CorrelationError",
                )
            if result.status is DefaultRegionTranslationStatus.SUCCEEDED:

                def commit_success(
                    committed_region: OcrRegion = region,
                    committed_result: DefaultRegionTranslationResult = result,
                    committed_selection: ContextSelection | None = context_selection,
                ) -> None:
                    nonlocal enrichment_available
                    if progress_sink is not None:
                        progress_sink.commit(committed_region, committed_result)
                    persistence_ready = True
                    if context_recorder is not None:
                        with suppress(Exception):
                            context_recorder(
                                committed_region,
                                committed_result,
                                committed_selection,
                            )
                    if fast_persistence_recorder is not None:
                        persistence_ready = False
                        try:
                            persistence_ready = _checked_bool(
                                fast_persistence_recorder(
                                    committed_region,
                                    committed_result,
                                    committed_selection,
                                ),
                                "fast_persistence_recorder",
                            )
                        except Exception:
                            persistence_ready = False
                    if (
                        enrichment_queue is not None
                        and enrichment_available
                        and persistence_ready
                    ):
                        try:
                            if committed_selection is None:
                                enrichment_queue.enqueue(
                                    committed_region,
                                    committed_result,
                                )
                            else:
                                enrichment_queue.enqueue(
                                    committed_region,
                                    committed_result,
                                    committed_selection,
                                )
                        except Exception:
                            enrichment_available = False
                    completed.append(
                        ProfileRegionTranslation(
                            committed_region,
                            committed_result,
                        )
                    )

                try:
                    outcome = self._lifecycle.commit_if_current(
                        generation,
                        is_cancelled=is_cancelled,
                        is_current=lambda: is_current(capture_group_id),
                        commit=commit_success,
                    )
                except Exception:
                    self._lifecycle.cancel(generation)
                    if progress_sink is not None:
                        with suppress(Exception):
                            progress_sink.clear(result.correlation)
                    self._finalize_enrichment_group(
                        enrichment_queue,
                        capture_group_id,
                        ProfileTranslationStatus.CANCELLED,
                        group_started=enrichment_group_started,
                    )
                    raise
                if outcome is not ProfileTranslationCommitOutcome.COMMITTED:
                    if progress_sink is not None:
                        with suppress(Exception):
                            progress_sink.clear(result.correlation)
                    return overall(
                        ProfileTranslationStatus.CANCELLED
                        if outcome is ProfileTranslationCommitOutcome.CANCELLED
                        else ProfileTranslationStatus.STALE
                    )
            elif result.status is DefaultRegionTranslationStatus.CANCELLED:
                self._lifecycle.cancel(generation)
                return overall(ProfileTranslationStatus.CANCELLED)
            elif result.status is DefaultRegionTranslationStatus.STALE:
                self._lifecycle.invalidate(generation)
                return overall(ProfileTranslationStatus.STALE)
            else:

                def commit_failure(
                    failed_region: OcrRegion = region,
                    failed_result: DefaultRegionTranslationResult = result,
                ) -> None:
                    if progress_sink is not None:
                        progress_sink.failed(failed_region, failed_result.status)
                    completed.append(ProfileRegionTranslation(failed_region, failed_result))

                try:
                    outcome = self._lifecycle.commit_if_current(
                        generation,
                        is_cancelled=is_cancelled,
                        is_current=lambda: is_current(capture_group_id),
                        commit=commit_failure,
                    )
                except Exception:
                    self._lifecycle.cancel(generation)
                    if progress_sink is not None:
                        with suppress(Exception):
                            progress_sink.clear(result.correlation)
                    self._finalize_enrichment_group(
                        enrichment_queue,
                        capture_group_id,
                        ProfileTranslationStatus.CANCELLED,
                        group_started=enrichment_group_started,
                    )
                    raise
                if outcome is not ProfileTranslationCommitOutcome.COMMITTED:
                    if progress_sink is not None:
                        with suppress(Exception):
                            progress_sink.clear(result.correlation)
                    return overall(
                        ProfileTranslationStatus.CANCELLED
                        if outcome is ProfileTranslationCommitOutcome.CANCELLED
                        else ProfileTranslationStatus.STALE
                    )

        success_count = sum(
            item.result.status is DefaultRegionTranslationStatus.SUCCEEDED for item in completed
        )
        if success_count == len(completed):
            return overall(ProfileTranslationStatus.SUCCEEDED)
        if success_count:
            return overall(ProfileTranslationStatus.PARTIAL)
        return overall(ProfileTranslationStatus.FAILED)

    def _new_id(self) -> str:
        value = str(self._id_factory())
        if not value:
            raise ValueError("id_factory must produce a non-empty value.")
        return value

    def _set_active_queue(
        self,
        capture_group_id: str,
        queue: EnrichmentQueue,
    ) -> None:
        with self._queue_lock:
            self._active_queue_group_id = capture_group_id
            self._active_enrichment_queue = queue

    def _queue_for_group(self, capture_group_id: str) -> EnrichmentQueue | None:
        with self._queue_lock:
            if self._active_queue_group_id != capture_group_id:
                return None
            return self._active_enrichment_queue

    def _clear_active_queue(self, capture_group_id: str) -> None:
        with self._queue_lock:
            if self._active_queue_group_id == capture_group_id:
                self._active_queue_group_id = None
                self._active_enrichment_queue = None

    def _finalize_enrichment_group(
        self,
        queue: EnrichmentQueue | None,
        capture_group_id: str,
        status: ProfileTranslationStatus,
        *,
        group_started: bool,
    ) -> None:
        if queue is None or not group_started:
            return
        if status in {
            ProfileTranslationStatus.CANCELLED,
            ProfileTranslationStatus.STALE,
        }:
            with suppress(Exception):
                queue.abort_group(capture_group_id)
            self._clear_active_queue(capture_group_id)
            return
        with suppress(Exception):
            queue.seal_group(capture_group_id)


def _checked_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{field_name} must return a boolean.")
    return value


def _selected_regions(request: ProfileTranslationRequest) -> tuple[OcrRegion, ...]:
    profile = request.profile
    if request.scope is ProfileTranslationScope.DEFAULT:
        return (profile.default_region,)
    if request.scope is ProfileTranslationScope.DEFAULT_AND_ADDITIONAL:
        return profile.automatic_regions
    if request.scope is ProfileTranslationScope.ALL_ENABLED:
        return (
            profile.default_region,
            *(
                region
                for region in profile.regions
                if region.id != profile.default_region_id and region.enabled
            ),
        )
    selected = profile.region(request.selected_region_id or "")
    if selected is None:
        raise AssertionError("validated selected Region disappeared from the snapshot")
    return (selected,)


def _context_for_region(
    request: ProfileTranslationRequest,
    region: OcrRegion,
    context_selector: ContextSelector | None,
) -> ContextSelection | None:
    if context_selector is None:
        return next(
            (
                selection
                for selected_region_id, selection in request.context_selections
                if selected_region_id == region.id
            ),
            None,
        )
    try:
        selection = context_selector(region)
    except Exception as error:
        raise _ContextSelectionFailure from error
    if selection is None:
        return None
    if not isinstance(selection, ContextSelection):
        raise _ContextSelectionFailure
    if selection.profile_id != request.profile.id or selection.session_id != request.session_id:
        raise _ContextSelectionFailure
    return selection


def _failed_status(
    completed: list[ProfileRegionTranslation],
) -> ProfileTranslationStatus:
    return (
        ProfileTranslationStatus.PARTIAL
        if any(item.result.status is DefaultRegionTranslationStatus.SUCCEEDED for item in completed)
        else ProfileTranslationStatus.FAILED
    )


__all__ = [
    "ContextRecorder",
    "ContextSelector",
    "EnrichmentQueue",
    "ProfileRegionTranslation",
    "ProfileTranslationCommitOutcome",
    "ProfileTranslationGeneration",
    "ProfileTranslationLifecycle",
    "ProfileTranslationProgressSink",
    "ProfileTranslationRequest",
    "ProfileTranslationResult",
    "ProfileTranslationScope",
    "ProfileTranslationStatus",
    "TranslateProfileRegions",
]
