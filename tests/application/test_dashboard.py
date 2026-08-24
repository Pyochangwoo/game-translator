from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from game_translator.application.dashboard import (
    DashboardDayRange,
    DashboardPerformance,
    DashboardQueryRequest,
    DashboardSnapshot,
    DashboardSummary,
    LearningDashboardQuery,
)


def _day() -> DashboardDayRange:
    return DashboardDayRange(
        date(2026, 8, 24),
        datetime(2026, 8, 23, 15, tzinfo=UTC),
        datetime(2026, 8, 24, 15, tzinfo=UTC),
    )


def _empty_snapshot(day: DashboardDayRange) -> DashboardSnapshot:
    return DashboardSnapshot(
        selected_day=day,
        summary=DashboardSummary(0, 0, 0, 0),
        performance=DashboardPerformance(None, None, None, 0),
        calendar_days=(),
        sessions=(),
        transcript=(),
        vocabulary=(),
        difficult_sentences=(),
    )


def test_day_range_requires_aware_utc_but_allows_dst_length() -> None:
    start = datetime(2026, 3, 28, 23, tzinfo=UTC)
    day = DashboardDayRange(
        date(2026, 3, 29),
        start,
        start + timedelta(hours=23),
    )
    assert day.end_utc - day.start_utc == timedelta(hours=23)

    with pytest.raises(ValueError, match="timezone-aware UTC"):
        DashboardDayRange(
            date(2026, 8, 24),
            datetime(2026, 8, 24),
            datetime(2026, 8, 25, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="must be UTC"):
        DashboardDayRange(
            date(2026, 8, 24),
            datetime(2026, 8, 24, tzinfo=timezone(timedelta(hours=9))),
            datetime(2026, 8, 25, tzinfo=timezone(timedelta(hours=9))),
        )
    with pytest.raises(ValueError, match="earlier"):
        DashboardDayRange(date(2026, 8, 24), start, start)


@pytest.mark.parametrize("limit", [0, 201, True])
def test_query_request_rejects_invalid_limits(limit: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        DashboardQueryRequest(_day(), (), limit)  # type: ignore[arg-type]


def test_query_request_rejects_duplicate_calendar_dates() -> None:
    day = _day()
    with pytest.raises(ValueError, match="duplicate"):
        DashboardQueryRequest(day, (day, day), 100)


def test_performance_preserves_empty_as_none_and_validates_ratio() -> None:
    assert DashboardPerformance(None, None, None, 0).sample_count == 0
    with pytest.raises(ValueError, match="None metrics"):
        DashboardPerformance(0.0, None, None, 0)
    with pytest.raises(ValueError, match="between 0 and 1"):
        DashboardPerformance(10.0, 20.0, 1.1, 2)


def test_learning_dashboard_query_delegates_and_validates_result() -> None:
    day = _day()
    request = DashboardQueryRequest(day, (), 25)
    expected = _empty_snapshot(day)

    class Repository:
        def __init__(self) -> None:
            self.requests: list[DashboardQueryRequest] = []

        def load(self, received: DashboardQueryRequest) -> DashboardSnapshot:
            self.requests.append(received)
            return expected

    repository = Repository()
    query = LearningDashboardQuery(repository)
    assert query.load(request) is expected
    assert repository.requests == [request]

    class InvalidRepository:
        def load(self, _request: DashboardQueryRequest) -> object:
            return object()

    with pytest.raises(TypeError, match="invalid snapshot"):
        LearningDashboardQuery(InvalidRepository()).load(request)
