from datetime import date, timedelta

import pytest
from PySide6.QtCore import QTimeZone

from game_translator.presentation.qt.dashboard_date import (
    build_dashboard_query_request,
)


def test_dashboard_request_builds_local_month_as_utc_half_open_ranges() -> None:
    request = build_dashboard_query_request(
        date(2026, 8, 24),
        time_zone=QTimeZone(b"Asia/Seoul"),
        limit=80,
    )

    assert request.limit == 80
    assert request.selected_day.local_date == date(2026, 8, 24)
    assert request.selected_day.start_utc.isoformat() == "2026-08-23T15:00:00+00:00"
    assert request.selected_day.end_utc.isoformat() == "2026-08-24T15:00:00+00:00"
    assert len(request.calendar_days) == 31
    assert request.calendar_days[0].local_date == date(2026, 8, 1)
    assert request.calendar_days[-1].local_date == date(2026, 8, 31)


def test_dashboard_request_preserves_dst_day_length() -> None:
    request = build_dashboard_query_request(
        date(2026, 3, 8),
        time_zone=QTimeZone(b"America/Los_Angeles"),
    )

    assert (
        request.selected_day.end_utc - request.selected_day.start_utc
        == timedelta(hours=23)
    )


def test_dashboard_request_validates_date_and_time_zone() -> None:
    with pytest.raises(TypeError, match="selected_date must be a date"):
        build_dashboard_query_request("2026-08-24")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="time_zone must be valid"):
        build_dashboard_query_request(date(2026, 8, 24), time_zone=QTimeZone())
