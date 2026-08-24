from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import sleep
from typing import Protocol

from game_translator.application.translation_cache import (
    CacheWrite,
    DetailCacheDescriptor,
    TranslationCacheKind,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.learning import LearningEventType
from game_translator.domain.models import RegionType
from game_translator.domain.text_source import TextSourceKind
from game_translator.domain.translation import (
    Stage1Result,
    Stage2Result,
    TranslationCorrelation,
    TranslationResult,
)


class RetryableLearningPersistenceError(RuntimeError):
    """Infrastructure classified a DB failure as safe to retry."""


class FastPersistenceOutcome(StrEnum):
    ADDED = "ADDED"
    DUPLICATE = "DUPLICATE"


@dataclass(frozen=True, slots=True)
class FastTranslationPersistence:
    profile_id: str
    game_id: str
    region_type: RegionType
    requested_text_source: TextSourceKind
    provider: str
    model: str
    result: DefaultRegionTranslationResult = field(repr=False)
    context_selection: ContextSelection | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        for field_name in ("profile_id", "game_id", "provider", "model"):
            value = getattr(self, field_name)
            if not isinstance(value, str):
                raise TypeError(f"{field_name} must be a string.")
            if not value.strip():
                raise ValueError(f"{field_name} must be non-empty text.")
        if not isinstance(self.region_type, RegionType):
            raise TypeError("region_type must be RegionType.")
        if not isinstance(self.requested_text_source, TextSourceKind):
            raise TypeError("requested_text_source must be TextSourceKind.")
        if not isinstance(self.result, DefaultRegionTranslationResult):
            raise TypeError("result must be DefaultRegionTranslationResult.")
        if self.result.status is not DefaultRegionTranslationStatus.SUCCEEDED:
            raise ValueError("only successful fast translations can be persisted.")
        if len(self.result.correlation.regions) != 1:
            raise ValueError("fast persistence requires one correlated Region.")
        if self.context_selection is not None:
            if not isinstance(self.context_selection, ContextSelection):
                raise TypeError("context_selection must be ContextSelection or None.")
            if (
                self.context_selection.profile_id != self.profile_id
                or self.context_selection.session_id
                != self.result.correlation.session_id
            ):
                raise ValueError(
                    "context_selection must match the fast result Profile and session."
                )


@dataclass(frozen=True, slots=True)
class LearningEventCommand:
    event_type: LearningEventType
    sentence_learning_item_id: str | None = None
    sentence_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.event_type, LearningEventType):
            raise TypeError("event_type must be LearningEventType.")
        item_target = self.sentence_learning_item_id
        sentence_target = self.sentence_id
        if (item_target is None) == (sentence_target is None):
            raise ValueError("an event requires exactly one item or sentence target.")
        target = item_target if item_target is not None else sentence_target
        if not isinstance(target, str) or not target.strip():
            raise ValueError("event target must be non-empty text.")
        sentence_event = self.event_type is LearningEventType.SENTENCE_DIFFICULT
        if sentence_event != (sentence_target is not None):
            raise ValueError(
                "SENTENCE_DIFFICULT requires a sentence target; item events require an item target."
            )


class LearningPersistenceRepository(Protocol):
    def record_fast(self, record: FastTranslationPersistence) -> FastPersistenceOutcome: ...

    def commit_enrichment(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None: ...

    def append_event(self, command: LearningEventCommand) -> None: ...

    def close_session(self, session_id: str, *, ended_at: datetime) -> None: ...

    def lookup_cache(
        self,
        cache_kind: TranslationCacheKind,
        cache_key: str,
    ) -> str | None: ...

    def store_cache(self, write: CacheWrite) -> None: ...

    def lookup_detail_cache(self, descriptor: DetailCacheDescriptor) -> str | None: ...

    def store_detail_cache(
        self,
        descriptor: DetailCacheDescriptor,
        result_json: str,
    ) -> None: ...


PersistenceErrorCallback = Callable[[str, BaseException], None]


@dataclass(slots=True)
class _WriterJob:
    operation: str
    payload: object
    completed: Event | None = None
    error: BaseException | None = None
    result: object = None


class SerializedLearningWriter:
    """Run every Phase 13 UoW on one bounded, owned worker thread."""

    def __init__(
        self,
        repository: LearningPersistenceRepository,
        *,
        on_error: PersistenceErrorCallback | None = None,
        queue_capacity: int = 1_024,
        retry_attempts: int = 3,
        retry_delay_seconds: float = 0.05,
        operation_timeout_seconds: float = 20.0,
        join_timeout_seconds: float = 5.0,
        thread_name: str = "learning-db-writer",
    ) -> None:
        for method_name in (
            "record_fast",
            "commit_enrichment",
            "append_event",
            "close_session",
            "lookup_cache",
            "store_cache",
            "lookup_detail_cache",
            "store_detail_cache",
        ):
            if not callable(getattr(repository, method_name, None)):
                raise TypeError(
                    "repository must implement the LearningPersistenceRepository contract."
                )
        if on_error is not None and not callable(on_error):
            raise TypeError("on_error must be callable or None.")
        if isinstance(queue_capacity, bool) or not isinstance(queue_capacity, int):
            raise TypeError("queue_capacity must be an integer.")
        if queue_capacity < 1:
            raise ValueError("queue_capacity must be positive.")
        if isinstance(retry_attempts, bool) or not isinstance(retry_attempts, int):
            raise TypeError("retry_attempts must be an integer.")
        if not 1 <= retry_attempts <= 10:
            raise ValueError("retry_attempts must be between 1 and 10.")
        for value, field_name, maximum in (
            (retry_delay_seconds, "retry_delay_seconds", 5.0),
            (operation_timeout_seconds, "operation_timeout_seconds", 120.0),
            (join_timeout_seconds, "join_timeout_seconds", 30.0),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"{field_name} must be a number.")
            if not 0 < float(value) <= maximum:
                raise ValueError(f"{field_name} must be between 0 and {maximum}.")
        if not isinstance(thread_name, str) or not thread_name.strip():
            raise ValueError("thread_name must be non-empty text.")
        self._repository = repository
        self._on_error = on_error
        self._queue: Queue[_WriterJob | None] = Queue(maxsize=queue_capacity)
        self._retry_attempts = retry_attempts
        self._retry_delay_seconds = float(retry_delay_seconds)
        self._operation_timeout_seconds = float(operation_timeout_seconds)
        self._join_timeout_seconds = float(join_timeout_seconds)
        self._thread = Thread(target=self._run, name=thread_name, daemon=True)
        self._state_lock = Lock()
        self._started = False
        self._closed = False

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
                raise RuntimeError("learning writer is closed.")
            if self._started:
                return
            self._started = True
            self._thread.start()

    def record_fast(self, record: FastTranslationPersistence) -> FastPersistenceOutcome:
        if not isinstance(record, FastTranslationPersistence):
            raise TypeError("record must be FastTranslationPersistence.")
        result = self._submit_and_wait(_WriterJob("record_fast", record, Event()))
        if not isinstance(result, FastPersistenceOutcome):
            raise TypeError("learning repository returned an invalid fast outcome.")
        return result

    def commit(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None:
        if not isinstance(correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(result, (Stage1Result, Stage2Result)):
            raise TypeError("result must be Stage1Result or Stage2Result.")
        self._submit_and_wait(
            _WriterJob("commit_enrichment", (correlation, result), Event())
        )

    def append_item_selection(self, item_id: str, *, checked: bool) -> bool:
        if not isinstance(checked, bool):
            raise TypeError("checked must be a boolean.")
        command = LearningEventCommand(
            LearningEventType.MARKED_UNKNOWN
            if checked
            else LearningEventType.UNMARKED,
            sentence_learning_item_id=item_id,
        )
        return self._submit_async(_WriterJob("append_event", command))

    def append_sentence_difficult(self, sentence_id: str) -> bool:
        return self._submit_async(
            _WriterJob(
                "append_event",
                LearningEventCommand(
                    LearningEventType.SENTENCE_DIFFICULT,
                    sentence_id=sentence_id,
                ),
            )
        )

    def record_sentence_difficult(self, sentence_id: str) -> None:
        if not isinstance(sentence_id, str) or not sentence_id.strip():
            raise ValueError("sentence_id must be non-empty text.")
        self._submit_and_wait(
            _WriterJob(
                "append_event",
                LearningEventCommand(
                    LearningEventType.SENTENCE_DIFFICULT,
                    sentence_id=sentence_id,
                ),
                Event(),
            )
        )

    def close_session(self, session_id: str, *, ended_at: datetime) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be non-empty text.")
        if not isinstance(ended_at, datetime):
            raise TypeError("ended_at must be a datetime.")
        self._submit_and_wait(
            _WriterJob("close_session", (session_id, ended_at), Event())
        )

    def end_session(self, session_id: str, *, ended_at: datetime) -> bool:
        """Queue a Profile-switch session boundary without blocking the caller."""

        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be non-empty text.")
        if not isinstance(ended_at, datetime):
            raise TypeError("ended_at must be a datetime.")
        return self._submit_async(
            _WriterJob("close_session", (session_id, ended_at))
        )

    def close(self) -> bool:
        with self._state_lock:
            if self._closed:
                started = self._started
            else:
                self._closed = True
                started = self._started
        if not started:
            return True
        try:
            self._queue.put(None, timeout=self._operation_timeout_seconds)
        except Full:
            return False
        self._thread.join(self._join_timeout_seconds)
        return not self._thread.is_alive()

    def lookup_cache(
        self,
        cache_kind: TranslationCacheKind,
        cache_key: str,
    ) -> str | None:
        if not isinstance(cache_kind, TranslationCacheKind):
            raise TypeError("cache_kind must be TranslationCacheKind.")
        job = _WriterJob("lookup_cache", (cache_kind, cache_key), Event())
        result = self._submit_and_wait(job)
        if result is not None and not isinstance(result, str):
            raise TypeError("cache repository returned an invalid payload.")
        return result

    def store_cache(self, write: CacheWrite) -> bool:
        if not isinstance(write, CacheWrite):
            raise TypeError("write must be CacheWrite.")
        return self._submit_async(_WriterJob("store_cache", write))

    def lookup_detail_cache(self, descriptor: DetailCacheDescriptor) -> str | None:
        if not isinstance(descriptor, DetailCacheDescriptor):
            raise TypeError("descriptor must be DetailCacheDescriptor.")
        job = _WriterJob("lookup_detail_cache", descriptor, Event())
        result = self._submit_and_wait(job)
        if result is not None and not isinstance(result, str):
            raise TypeError("detail cache repository returned an invalid payload.")
        return result

    def store_detail_cache(
        self,
        descriptor: DetailCacheDescriptor,
        result_json: str,
    ) -> bool:
        if not isinstance(descriptor, DetailCacheDescriptor):
            raise TypeError("descriptor must be DetailCacheDescriptor.")
        if not isinstance(result_json, str) or not result_json.strip():
            raise ValueError("result_json must be non-empty text.")
        return self._submit_async(
            _WriterJob("store_detail_cache", (descriptor, result_json))
        )

    def _submit_and_wait(self, job: _WriterJob) -> object:
        with self._state_lock:
            if self._closed:
                raise RuntimeError("learning writer is closed.")
            if not self._started:
                raise RuntimeError("learning writer is not started.")
            try:
                self._queue.put(job, timeout=self._operation_timeout_seconds)
            except Full:
                raise TimeoutError("learning writer queue is full.") from None
        completed = job.completed
        if completed is None or not completed.wait(self._operation_timeout_seconds):
            raise TimeoutError("learning persistence operation timed out.")
        if job.error is not None:
            raise job.error
        return job.result

    def _submit_async(self, job: _WriterJob) -> bool:
        queue_full = False
        with self._state_lock:
            if self._closed or not self._started:
                return False
            try:
                self._queue.put_nowait(job)
            except Full:
                queue_full = True
        if queue_full:
            self._report_error(
                job.operation,
                RuntimeError("learning writer queue is full"),
            )
            return False
        return True

    def _run(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=0.5)
            except Empty:
                continue
            try:
                if job is None:
                    return
                self._execute_with_retry(job)
            finally:
                self._queue.task_done()

    def _execute_with_retry(self, job: _WriterJob) -> None:
        try:
            for attempt in range(1, self._retry_attempts + 1):
                try:
                    self._execute(job)
                    return
                except RetryableLearningPersistenceError:
                    if attempt >= self._retry_attempts:
                        raise
                    sleep(self._retry_delay_seconds * attempt)
        except BaseException as error:
            job.error = error
            self._report_error(job.operation, error)
        finally:
            if job.completed is not None:
                job.completed.set()

    def _execute(self, job: _WriterJob) -> None:
        if job.operation == "record_fast":
            job.result = self._repository.record_fast(job.payload)  # type: ignore[arg-type]
            return
        if job.operation == "commit_enrichment":
            correlation, result = job.payload  # type: ignore[misc]
            self._repository.commit_enrichment(correlation, result)
            return
        if job.operation == "append_event":
            self._repository.append_event(job.payload)  # type: ignore[arg-type]
            return
        if job.operation == "close_session":
            session_id, ended_at = job.payload  # type: ignore[misc]
            self._repository.close_session(session_id, ended_at=ended_at)
            return
        if job.operation == "lookup_cache":
            cache_kind, cache_key = job.payload  # type: ignore[misc]
            job.result = self._repository.lookup_cache(cache_kind, cache_key)
            return
        if job.operation == "store_cache":
            self._repository.store_cache(job.payload)  # type: ignore[arg-type]
            return
        if job.operation == "lookup_detail_cache":
            job.result = self._repository.lookup_detail_cache(job.payload)  # type: ignore[arg-type]
            return
        if job.operation == "store_detail_cache":
            descriptor, result_json = job.payload  # type: ignore[misc]
            self._repository.store_detail_cache(descriptor, result_json)
            return
        raise RuntimeError("unknown learning writer operation.")

    def _report_error(self, operation: str, error: BaseException) -> None:
        callback = self._on_error
        if callback is not None:
            with suppress(Exception):
                callback(operation, error)


__all__ = [
    "FastPersistenceOutcome",
    "FastTranslationPersistence",
    "LearningEventCommand",
    "LearningPersistenceRepository",
    "RetryableLearningPersistenceError",
    "SerializedLearningWriter",
]
