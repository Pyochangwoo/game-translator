from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from threading import Event, Lock, Thread, Timer
from typing import Protocol

from game_translator.application.ports.translation import ChatCompletionRequest
from game_translator.application.progressive_enrichment import (
    EnrichmentEnqueueOutcome,
    EnrichmentRunResult,
    EnrichmentRunStatus,
    ProgressiveEnrichmentScheduler,
    StructuredEnrichmentExecutor,
)
from game_translator.application.translation_validation import (
    Stage1ValidationContext,
    Stage2ValidationContext,
)
from game_translator.application.use_cases.probe_ai_connection import (
    make_transport_compatible_json_schema,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
)
from game_translator.application.use_cases.translate_structured import (
    TranslationExecutionResult,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.profile import OcrRegion
from game_translator.domain.translation import TranslationCorrelation


class OwnedStructuredEnrichmentExecutor(StructuredEnrichmentExecutor, Protocol):
    def close(self) -> None: ...


CancellationProbe = Callable[[], bool]
ExecutorFactory = Callable[[CancellationProbe], OwnedStructuredEnrichmentExecutor]
EnrichmentResultCallback = Callable[[EnrichmentRunResult], None]


class TransportCompatibleStructuredExecutor:
    """Apply llama transport compatibility only at the infrastructure boundary."""

    def __init__(
        self,
        delegate: StructuredEnrichmentExecutor,
        *,
        close: Callable[[], None] | None = None,
        cancel: Callable[[TranslationCorrelation], None] | None = None,
        stage_timeout_seconds: float | None = None,
    ) -> None:
        if not callable(getattr(delegate, "execute", None)):
            raise TypeError("delegate must provide execute.")
        if close is not None and not callable(close):
            raise TypeError("close must be callable or None.")
        if cancel is not None and not callable(cancel):
            raise TypeError("cancel must be callable or None.")
        if stage_timeout_seconds is not None:
            if isinstance(stage_timeout_seconds, bool) or not isinstance(
                stage_timeout_seconds,
                (int, float),
            ):
                raise TypeError("stage_timeout_seconds must be a number or None.")
            if not 0 < float(stage_timeout_seconds) <= 30:
                raise ValueError(
                    "stage_timeout_seconds must be between 0 and 30 seconds."
                )
            if cancel is None:
                raise ValueError("a stage timeout requires a cancellation callback.")
        self._delegate = delegate
        self._close_callback = close
        self._cancel_callback = cancel
        self._stage_timeout_seconds = (
            None
            if stage_timeout_seconds is None
            else float(stage_timeout_seconds)
        )
        self._close_lock = Lock()
        self._closed = False

    def execute(
        self,
        request: ChatCompletionRequest,
        context: Stage1ValidationContext | Stage2ValidationContext,
    ) -> TranslationExecutionResult:
        if not isinstance(request, ChatCompletionRequest):
            raise TypeError("request must be ChatCompletionRequest.")
        schema = request.json_schema
        transport_request = (
            request
            if schema is None
            else replace(
                request,
                json_schema=make_transport_compatible_json_schema(schema),
            )
        )
        deadline = self._stage_timeout_seconds
        cancel = self._cancel_callback
        timer: Timer | None = None
        finished = Event()
        if deadline is not None and cancel is not None:

            def cancel_at_deadline() -> None:
                if finished.is_set():
                    return
                with suppress(Exception):
                    cancel(request.correlation)

            timer = Timer(deadline, cancel_at_deadline)
            timer.daemon = True
            timer.start()
        try:
            return self._delegate.execute(transport_request, context)
        finally:
            finished.set()
            if timer is not None:
                timer.cancel()

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        if self._close_callback is not None:
            self._close_callback()


class StructuredEnrichmentWorker:
    """Own one low-priority scheduler drain thread and its network executors.

    The scheduler remains the cancellation/commit authority. ``close`` requests
    cooperative cancellation and performs a bounded join; it never claims to kill a
    Python or provider thread forcibly.
    """

    def __init__(
        self,
        scheduler: ProgressiveEnrichmentScheduler,
        executor_factory: ExecutorFactory,
        *,
        on_result: EnrichmentResultCallback | None = None,
        join_timeout_seconds: float = 2.0,
        thread_name: str = "structured-enrichment-low-priority",
    ) -> None:
        if not isinstance(scheduler, ProgressiveEnrichmentScheduler):
            raise TypeError("scheduler must be ProgressiveEnrichmentScheduler.")
        if not callable(executor_factory):
            raise TypeError("executor_factory must be callable.")
        if on_result is not None and not callable(on_result):
            raise TypeError("on_result must be callable or None.")
        if isinstance(join_timeout_seconds, bool) or not isinstance(
            join_timeout_seconds,
            (int, float),
        ):
            raise TypeError("join_timeout_seconds must be a number.")
        timeout = float(join_timeout_seconds)
        if not 0 < timeout <= 30:
            raise ValueError("join_timeout_seconds must be between 0 and 30.")
        if not isinstance(thread_name, str) or not thread_name.strip():
            raise ValueError("thread_name must be non-empty text.")
        self._scheduler = scheduler
        self._executor_factory = executor_factory
        self._on_result = on_result
        self._join_timeout_seconds = timeout
        self._wake = Event()
        self._stop = Event()
        self._state_lock = Lock()
        self._started = False
        self._closed = False
        self._thread = Thread(
            target=self._run,
            name=thread_name,
            daemon=True,
        )

    @property
    def scheduler(self) -> ProgressiveEnrichmentScheduler:
        return self._scheduler

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    @property
    def closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def start(self) -> None:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("Structured enrichment worker is closed.")
            if self._started:
                return
            self._started = True
            self._thread.start()

    def begin_group(self, capture_group_id: str, session_id: str) -> None:
        self._require_open()
        self._scheduler.begin_group(capture_group_id, session_id)

    def enqueue(
        self,
        region: OcrRegion,
        result: DefaultRegionTranslationResult,
        context_selection: ContextSelection | None = None,
    ) -> EnrichmentEnqueueOutcome:
        self._require_open()
        outcome = self._scheduler.enqueue(region, result, context_selection)
        if (
            outcome is EnrichmentEnqueueOutcome.ENQUEUED
            and self._scheduler.fast_group_sealed
        ):
            self._wake.set()
        return outcome

    def seal_group(self, capture_group_id: str) -> bool:
        if self.closed:
            return False
        sealed = self._scheduler.seal_group(capture_group_id)
        if sealed:
            self._wake.set()
        return sealed

    def abort_group(self, capture_group_id: str) -> bool:
        if self.closed:
            return False
        aborted = self._scheduler.abort_group(capture_group_id)
        if aborted:
            self._wake.set()
        return aborted

    def close(self) -> bool:
        with self._state_lock:
            if self._closed:
                started = self._started
            else:
                self._closed = True
                started = self._started
                self._stop.set()
                self._scheduler.close()
                self._wake.set()
        if not started:
            return True
        self._thread.join(self._join_timeout_seconds)
        return not self._thread.is_alive()

    def _require_open(self) -> None:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("Structured enrichment worker is closed.")
            if not self._started:
                raise RuntimeError("Structured enrichment worker is not started.")

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait()
            self._wake.clear()
            if self._stop.is_set():
                return
            capture_group_id = self._scheduler.active_group_id
            if capture_group_id is None or not self._scheduler.fast_group_sealed:
                continue

            def startup_cancelled(
                expected_group_id: str = capture_group_id,
            ) -> bool:
                return (
                    self._stop.is_set()
                    or self._scheduler.active_group_id != expected_group_id
                    or not self._scheduler.fast_group_sealed
                )

            executor: OwnedStructuredEnrichmentExecutor | None = None
            try:
                executor = self._executor_factory(startup_cancelled)
                if not callable(getattr(executor, "execute", None)) or not callable(
                    getattr(executor, "close", None)
                ):
                    raise TypeError("executor_factory returned an invalid executor.")
                self._drain(executor, capture_group_id)
            except Exception as error:
                if not startup_cancelled():
                    self._publish(
                        EnrichmentRunResult(
                            EnrichmentRunStatus.FAILED,
                            error_type=_safe_error_type(error),
                        )
                    )
            finally:
                if executor is not None:
                    with suppress(Exception):
                        executor.close()

    def _drain(
        self,
        executor: OwnedStructuredEnrichmentExecutor,
        capture_group_id: str,
    ) -> None:
        while not self._stop.is_set():
            if (
                self._scheduler.active_group_id != capture_group_id
                or not self._scheduler.fast_group_sealed
            ):
                return
            result = self._scheduler.run_next(
                executor,
                expected_group_id=capture_group_id,
            )
            if result.status in {
                EnrichmentRunStatus.IDLE,
                EnrichmentRunStatus.WAITING_FOR_FAST_GROUP,
                EnrichmentRunStatus.BUSY,
                EnrichmentRunStatus.CLOSED,
            }:
                return
            self._publish(result)

    def _publish(self, result: EnrichmentRunResult) -> None:
        callback = self._on_result
        if callback is not None:
            with suppress(Exception):
                callback(result)


def _safe_error_type(error: BaseException) -> str:
    error_type = type(error).__name__
    return error_type if error_type.isidentifier() else "Exception"


__all__ = [
    "OwnedStructuredEnrichmentExecutor",
    "StructuredEnrichmentWorker",
    "TransportCompatibleStructuredExecutor",
]
