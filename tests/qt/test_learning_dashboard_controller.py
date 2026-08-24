from __future__ import annotations

import threading
from datetime import UTC, date, datetime, timedelta

from PySide6.QtCore import QObject, Signal

from game_translator.application.dashboard import (
    DashboardDayRange,
    DashboardPerformance,
    DashboardQueryRequest,
    DashboardSnapshot,
    DashboardSummary,
    DashboardTranscriptEntry,
)
from game_translator.presentation.qt.learning_dashboard_controller import (
    LearningDashboardController,
)


class _Widget(QObject):
    refresh_requested = Signal(object)
    difficult_sentence_requested = Signal(str)

    def __init__(self, selected_date: date) -> None:
        super().__init__()
        self._selected_date = selected_date
        self.loading: list[bool] = []
        self.snapshots: list[DashboardSnapshot] = []
        self.errors: list[str] = []
        self.busy: list[tuple[str | None, bool]] = []
        self.ui_threads: list[int] = []

    def bind_refresh(self, callback) -> None:
        self.refresh_requested.connect(callback)

    def bind_add_difficult(self, callback) -> None:
        self.difficult_sentence_requested.connect(callback)

    def selected_date(self) -> date:
        return self._selected_date

    def select_date(self, selected_date: date) -> None:
        self._selected_date = selected_date

    def set_loading(self, loading: bool) -> None:
        self.ui_threads.append(threading.get_ident())
        self.loading.append(loading)

    def show_snapshot(self, snapshot: DashboardSnapshot) -> None:
        self.ui_threads.append(threading.get_ident())
        self.snapshots.append(snapshot)

    def show_error(self, message: str) -> None:
        self.ui_threads.append(threading.get_ident())
        self.errors.append(message)

    def set_difficult_action_busy(
        self,
        sentence_id: str | None,
        busy: bool,
    ) -> None:
        self.ui_threads.append(threading.get_ident())
        self.busy.append((sentence_id, busy))


def _day(local_date: date) -> DashboardDayRange:
    start = datetime(
        local_date.year,
        local_date.month,
        local_date.day,
        tzinfo=UTC,
    )
    return DashboardDayRange(local_date, start, start + timedelta(days=1))


def _request(local_date: date) -> DashboardQueryRequest:
    selected_day = _day(local_date)
    return DashboardQueryRequest(selected_day, (selected_day,), limit=100)


def _snapshot(
    local_date: date,
    *,
    difficult_sentence_id: str | None = None,
) -> DashboardSnapshot:
    difficult = (
        ()
        if difficult_sentence_id is None
        else (
            DashboardTranscriptEntry(
                difficult_sentence_id,
                "session-1",
                "Game",
                "Open the gate.",
                "문을 열어.",
                datetime(2026, 8, 24, 3, tzinfo=UTC),
                True,
            ),
        )
    )
    return DashboardSnapshot(
        selected_day=_day(local_date),
        summary=DashboardSummary(1, 1, 0, len(difficult)),
        performance=DashboardPerformance(None, None, None, 0),
        calendar_days=(),
        sessions=(),
        transcript=difficult,
        vocabulary=(),
        difficult_sentences=difficult,
    )


def test_query_runs_off_ui_and_discards_stale_generation(qtbot) -> None:
    first_date = date(2026, 8, 23)
    second_date = date(2026, 8, 24)
    first_started = threading.Event()
    release_first = threading.Event()
    query_threads: list[int] = []

    class Query:
        def load(self, request: DashboardQueryRequest) -> DashboardSnapshot:
            query_threads.append(threading.get_ident())
            if request.selected_day.local_date == first_date:
                first_started.set()
                assert release_first.wait(timeout=5)
            return _snapshot(request.selected_day.local_date)

    widget = _Widget(first_date)
    controller = LearningDashboardController(
        Query(),
        widget,
        lambda _sentence_id: None,
        _request,
    )
    try:
        widget.refresh_requested.emit(first_date)
        qtbot.waitUntil(first_started.is_set, timeout=2_000)
        widget.select_date(second_date)
        widget.refresh_requested.emit(second_date)
        qtbot.waitUntil(lambda: widget.snapshots == [_snapshot(second_date)])

        release_first.set()
        qtbot.wait(100)

        assert widget.snapshots == [_snapshot(second_date)]
        assert widget.errors == []
        ui_thread = threading.get_ident()
        assert query_threads and all(item != ui_thread for item in query_threads)
        assert widget.ui_threads and set(widget.ui_threads) == {ui_thread}
    finally:
        release_first.set()
        assert controller.close()


def test_query_burst_coalesces_to_the_latest_pending_request(qtbot) -> None:
    first_date = date(2026, 8, 1)
    first_started = threading.Event()
    release_first = threading.Event()
    loaded_dates: list[date] = []
    query_threads: list[int] = []

    class Query:
        def load(self, request: DashboardQueryRequest) -> DashboardSnapshot:
            loaded_date = request.selected_day.local_date
            loaded_dates.append(loaded_date)
            query_threads.append(threading.get_ident())
            if loaded_date == first_date:
                first_started.set()
                assert release_first.wait(timeout=5)
            return _snapshot(loaded_date)

    widget = _Widget(first_date)
    controller = LearningDashboardController(
        Query(),
        widget,
        lambda _sentence_id: None,
        _request,
    )
    try:
        widget.refresh_requested.emit(first_date)
        qtbot.waitUntil(first_started.is_set, timeout=2_000)
        requested_dates = [date(2026, 8, day) for day in range(2, 25)]
        for requested_date in requested_dates:
            widget.select_date(requested_date)
            widget.refresh_requested.emit(requested_date)

        release_first.set()
        latest_date = requested_dates[-1]
        qtbot.waitUntil(
            lambda: widget.snapshots == [_snapshot(latest_date)],
            timeout=2_000,
        )

        assert loaded_dates == [first_date, latest_date]
        assert len(set(query_threads)) == 1
    finally:
        release_first.set()
        assert controller.close()


def test_difficult_write_is_deduplicated_off_ui_and_refreshes_current_date(
    qtbot,
) -> None:
    selected_date = date(2026, 8, 24)
    write_started = threading.Event()
    release_write = threading.Event()
    write_threads: list[int] = []
    query_threads: list[int] = []
    writes: list[str] = []

    class Query:
        def load(self, request: DashboardQueryRequest) -> DashboardSnapshot:
            query_threads.append(threading.get_ident())
            return _snapshot(
                request.selected_day.local_date,
                difficult_sentence_id="sentence-1",
            )

    def record(sentence_id: str) -> None:
        write_threads.append(threading.get_ident())
        writes.append(sentence_id)
        write_started.set()
        assert release_write.wait(timeout=5)

    widget = _Widget(selected_date)
    controller = LearningDashboardController(Query(), widget, record, _request)
    try:
        widget.difficult_sentence_requested.emit("sentence-1")
        widget.difficult_sentence_requested.emit("sentence-1")
        qtbot.waitUntil(write_started.is_set, timeout=2_000)
        assert writes == ["sentence-1"]
        assert widget.busy.count(("sentence-1", True)) == 1

        release_write.set()
        qtbot.waitUntil(lambda: len(widget.snapshots) == 1, timeout=2_000)
        assert widget.snapshots[0].difficult_sentences[0].sentence_id == "sentence-1"
        assert ("sentence-1", False) in widget.busy

        widget.difficult_sentence_requested.emit("sentence-1")
        qtbot.wait(50)
        assert writes == ["sentence-1"]
        ui_thread = threading.get_ident()
        assert write_threads and all(item != ui_thread for item in write_threads)
        assert query_threads and all(item != ui_thread for item in query_threads)
    finally:
        release_write.set()
        assert controller.close()


def test_query_and_write_failures_use_fixed_messages(qtbot) -> None:
    selected_date = date(2026, 8, 24)

    class Query:
        def load(self, _request: DashboardQueryRequest) -> DashboardSnapshot:
            raise RuntimeError("SELECT secret FROM private_table")

    def fail_write(_sentence_id: str) -> None:
        raise RuntimeError("database password and SQL")

    widget = _Widget(selected_date)
    controller = LearningDashboardController(Query(), widget, fail_write, _request)
    try:
        widget.refresh_requested.emit(selected_date)
        qtbot.waitUntil(lambda: len(widget.errors) == 1)
        assert "SELECT" not in widget.errors[0]
        assert "secret" not in widget.errors[0]

        widget.difficult_sentence_requested.emit("sentence-1")
        qtbot.waitUntil(lambda: len(widget.errors) == 2)
        assert "password" not in widget.errors[1]
        assert "SQL" not in widget.errors[1]
        assert ("sentence-1", False) in widget.busy
        assert widget.snapshots == []
    finally:
        assert controller.close()


def test_close_is_bounded_idempotent_and_discards_late_result(qtbot) -> None:
    selected_date = date(2026, 8, 24)
    query_started = threading.Event()
    release_query = threading.Event()

    class Query:
        def load(self, request: DashboardQueryRequest) -> DashboardSnapshot:
            query_started.set()
            assert release_query.wait(timeout=5)
            return _snapshot(request.selected_day.local_date)

    widget = _Widget(selected_date)
    controller = LearningDashboardController(
        Query(),
        widget,
        lambda _sentence_id: None,
        _request,
        join_timeout_seconds=0.02,
    )
    widget.refresh_requested.emit(selected_date)
    qtbot.waitUntil(query_started.is_set, timeout=2_000)

    started = datetime.now(tz=UTC)
    assert controller.close() is False
    elapsed = (datetime.now(tz=UTC) - started).total_seconds()
    assert elapsed < 0.5

    release_query.set()
    qtbot.wait(100)
    assert widget.snapshots == []
    assert widget.errors == []
    assert controller.close() is True
    assert controller.close() is True
