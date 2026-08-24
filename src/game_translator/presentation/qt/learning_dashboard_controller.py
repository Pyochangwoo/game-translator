from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from threading import Condition, Lock, Thread, current_thread
from time import monotonic
from typing import Protocol

from PySide6.QtCore import QObject, Qt, Signal, Slot

from game_translator.application.dashboard import (
    DashboardQueryRequest,
    DashboardSnapshot,
    LearningDashboardQuery,
)

_LOAD_ERROR_MESSAGE = "학습 기록 조회에 실패했습니다. 잠시 후 다시 시도해 주세요."
_WRITE_ERROR_MESSAGE = "어려운 문장 저장에 실패했습니다. 잠시 후 다시 시도해 주세요."


class LearningDashboardView(Protocol):
    def bind_refresh(self, callback: Callable[[date], None]) -> None: ...

    def bind_add_difficult(self, callback: Callable[[str], None]) -> None: ...

    def selected_date(self) -> date: ...

    def set_loading(self, loading: bool) -> None: ...

    def show_snapshot(self, snapshot: DashboardSnapshot) -> None: ...

    def show_error(self, message: str) -> None: ...

    def set_difficult_action_busy(
        self,
        sentence_id: str | None,
        busy: bool,
    ) -> None: ...


class _ControllerSignals(QObject):
    query_succeeded = Signal(object)
    query_failed = Signal(object)
    difficult_succeeded = Signal(object)
    difficult_failed = Signal(object)


@dataclass(frozen=True, slots=True)
class _QuerySucceeded:
    generation: int
    snapshot: DashboardSnapshot


@dataclass(frozen=True, slots=True)
class _QueryFailed:
    generation: int


@dataclass(frozen=True, slots=True)
class _DifficultWriteFinished:
    sentence_id: str


class LearningDashboardController(QObject):
    """Own Dashboard reads and writes independently from translation tasks."""

    def __init__(
        self,
        query: LearningDashboardQuery,
        widget: LearningDashboardView,
        record_sentence_difficult: Callable[[str], None],
        request_factory: Callable[[date], DashboardQueryRequest],
        *,
        join_timeout_seconds: float = 2.0,
        parent: QObject | None = None,
    ) -> None:
        if not callable(getattr(query, "load", None)):
            raise TypeError("query must provide load().")
        for method_name in (
            "bind_refresh",
            "bind_add_difficult",
            "selected_date",
            "set_loading",
            "show_snapshot",
            "show_error",
            "set_difficult_action_busy",
        ):
            if not callable(getattr(widget, method_name, None)):
                raise TypeError("widget must implement the LearningDashboardView contract.")
        if not callable(record_sentence_difficult):
            raise TypeError("record_sentence_difficult must be callable.")
        if not callable(request_factory):
            raise TypeError("request_factory must be callable.")
        if (
            isinstance(join_timeout_seconds, bool)
            or not isinstance(join_timeout_seconds, (int, float))
            or not 0 < float(join_timeout_seconds) <= 30
        ):
            raise ValueError("join_timeout_seconds must be between 0 and 30.")

        super().__init__(parent)
        self._query = query
        self._widget = widget
        self._record_sentence_difficult = record_sentence_difficult
        self._request_factory = request_factory
        self._join_timeout_seconds = float(join_timeout_seconds)
        self._signals = _ControllerSignals(self)
        self._state_lock = Lock()
        self._condition = Condition(self._state_lock)
        self._closed = False
        self._query_generation = 0
        self._pending_query: tuple[int, DashboardQueryRequest] | None = None
        self._difficult_queue: deque[str] = deque()
        self._pending_difficult_sentence_ids: set[str] = set()
        self._difficult_sentence_ids: set[str] = set()
        self._reader_thread = Thread(
            target=self._query_loop,
            name="learning-dashboard-query",
            daemon=True,
        )
        self._writer_thread = Thread(
            target=self._write_loop,
            name="learning-dashboard-write",
            daemon=True,
        )

        self._signals.query_succeeded.connect(
            self._query_succeeded,
            Qt.ConnectionType.QueuedConnection,
        )
        self._signals.query_failed.connect(
            self._query_failed,
            Qt.ConnectionType.QueuedConnection,
        )
        self._signals.difficult_succeeded.connect(
            self._difficult_succeeded,
            Qt.ConnectionType.QueuedConnection,
        )
        self._signals.difficult_failed.connect(
            self._difficult_failed,
            Qt.ConnectionType.QueuedConnection,
        )
        widget.bind_refresh(self.refresh)
        widget.bind_add_difficult(self.add_difficult_sentence)
        self._start_workers()

    @property
    def closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def refresh(self, selected_date: date | None = None) -> bool:
        if selected_date is None:
            selected_date = self._widget.selected_date()
        if not isinstance(selected_date, date) or isinstance(selected_date, datetime):
            raise TypeError("selected_date must be a date.")
        with self._state_lock:
            if self._closed:
                return False
            self._query_generation += 1
            generation = self._query_generation
        try:
            request = self._request_factory(selected_date)
            if not isinstance(request, DashboardQueryRequest):
                raise TypeError("request_factory returned an invalid request.")
        except Exception:
            with self._condition:
                if generation == self._query_generation:
                    self._pending_query = None
            self._show_current_query_error(generation)
            return False

        with self._condition:
            if self._closed or generation != self._query_generation:
                return False
            self._pending_query = (generation, request)
            self._condition.notify_all()
        self._widget.set_loading(True)
        return True

    def add_difficult_sentence(self, sentence_id: str) -> bool:
        if not isinstance(sentence_id, str) or not sentence_id.strip():
            raise ValueError("sentence_id must be non-empty text.")
        with self._condition:
            if self._closed:
                return False
            if (
                sentence_id in self._pending_difficult_sentence_ids
                or sentence_id in self._difficult_sentence_ids
            ):
                return False
            self._pending_difficult_sentence_ids.add(sentence_id)
            self._difficult_queue.append(sentence_id)
            self._condition.notify_all()
        self._widget.set_difficult_action_busy(sentence_id, True)
        return True

    def close(self) -> bool:
        with self._condition:
            first_close = not self._closed
            self._closed = True
            self._query_generation += 1
            self._pending_query = None
            self._pending_difficult_sentence_ids.clear()
            self._condition.notify_all()
        if first_close:
            self._widget.set_loading(False)
            self._widget.set_difficult_action_busy(None, False)

        deadline = monotonic() + self._join_timeout_seconds
        workers = (self._reader_thread, self._writer_thread)
        for worker in workers:
            if worker is current_thread():
                continue
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            worker.join(remaining)
        return not any(worker.is_alive() for worker in workers)

    def _start_workers(self) -> None:
        started: list[Thread] = []
        try:
            for worker in (self._reader_thread, self._writer_thread):
                worker.start()
                started.append(worker)
        except BaseException:
            with self._condition:
                self._closed = True
                self._condition.notify_all()
            deadline = monotonic() + self._join_timeout_seconds
            for worker in started:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    break
                worker.join(remaining)
            raise

    def _query_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._closed or self._pending_query is not None
                )
                if self._closed:
                    return
                pending_query = self._pending_query
                self._pending_query = None
            assert pending_query is not None
            generation, request = pending_query
            try:
                snapshot = self._query.load(request)
                if not isinstance(snapshot, DashboardSnapshot):
                    raise TypeError("query returned an invalid Dashboard snapshot.")
            except Exception:
                self._emit_if_open(
                    self._signals.query_failed,
                    _QueryFailed(generation),
                )
                continue
            self._emit_if_open(
                self._signals.query_succeeded,
                _QuerySucceeded(generation, snapshot),
            )

    def _write_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._closed or bool(self._difficult_queue)
                )
                if not self._difficult_queue:
                    return
                sentence_id = self._difficult_queue.popleft()
            try:
                self._record_sentence_difficult(sentence_id)
            except Exception:
                self._emit_if_open(
                    self._signals.difficult_failed,
                    _DifficultWriteFinished(sentence_id),
                )
                continue
            self._emit_if_open(
                self._signals.difficult_succeeded,
                _DifficultWriteFinished(sentence_id),
            )

    def _is_current_query(self, generation: int) -> bool:
        with self._state_lock:
            return not self._closed and generation == self._query_generation

    def _emit_if_open(self, signal: Signal, outcome: object) -> None:
        with self._state_lock:
            if self._closed:
                return
            signal.emit(outcome)

    def _pending_difficult_ids(self) -> tuple[str, ...]:
        with self._state_lock:
            return tuple(self._pending_difficult_sentence_ids)

    def _restore_pending_actions(self) -> None:
        for sentence_id in self._pending_difficult_ids():
            self._widget.set_difficult_action_busy(sentence_id, True)

    def _show_current_query_error(self, generation: int) -> None:
        if not self._is_current_query(generation):
            return
        self._widget.set_loading(False)
        self._widget.show_error(_LOAD_ERROR_MESSAGE)
        self._restore_pending_actions()

    @Slot(object)
    def _query_succeeded(self, outcome: object) -> None:
        if not isinstance(outcome, _QuerySucceeded):
            return
        if not self._is_current_query(outcome.generation):
            return
        difficult_ids = {
            entry.sentence_id for entry in outcome.snapshot.difficult_sentences
        }
        with self._state_lock:
            self._difficult_sentence_ids.update(difficult_ids)
        self._widget.set_loading(False)
        self._widget.show_snapshot(outcome.snapshot)
        self._restore_pending_actions()

    @Slot(object)
    def _query_failed(self, outcome: object) -> None:
        if not isinstance(outcome, _QueryFailed):
            return
        self._show_current_query_error(outcome.generation)

    @Slot(object)
    def _difficult_succeeded(self, outcome: object) -> None:
        if not isinstance(outcome, _DifficultWriteFinished):
            return
        sentence_id = outcome.sentence_id
        with self._state_lock:
            if self._closed:
                return
            self._pending_difficult_sentence_ids.discard(sentence_id)
            self._difficult_sentence_ids.add(sentence_id)
        self._widget.set_difficult_action_busy(sentence_id, False)
        self.refresh(self._widget.selected_date())

    @Slot(object)
    def _difficult_failed(self, outcome: object) -> None:
        if not isinstance(outcome, _DifficultWriteFinished):
            return
        sentence_id = outcome.sentence_id
        with self._state_lock:
            if self._closed:
                return
            self._pending_difficult_sentence_ids.discard(sentence_id)
        self._widget.set_difficult_action_busy(sentence_id, False)
        self._widget.show_error(_WRITE_ERROR_MESSAGE)
        self._restore_pending_actions()


__all__ = ["LearningDashboardController", "LearningDashboardView"]
