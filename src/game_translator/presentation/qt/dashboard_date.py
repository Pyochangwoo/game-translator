from __future__ import annotations

from calendar import monthrange
from datetime import UTC, date, datetime

from PySide6.QtCore import QDate, QDateTime, QTime, QTimeZone

from game_translator.application.dashboard import (
    DashboardDayRange,
    DashboardQueryRequest,
)


def build_dashboard_query_request(
    selected_date: date,
    *,
    time_zone: QTimeZone | None = None,
    limit: int = 100,
) -> DashboardQueryRequest:
    """Map one local calendar month to exact UTC half-open day ranges."""

    if not isinstance(selected_date, date) or isinstance(selected_date, datetime):
        raise TypeError("selected_date must be a date.")
    zone = QTimeZone.systemTimeZone() if time_zone is None else time_zone
    if not isinstance(zone, QTimeZone):
        raise TypeError("time_zone must be QTimeZone or None.")
    if not zone.isValid():
        raise ValueError("time_zone must be valid.")
    days_in_month = monthrange(selected_date.year, selected_date.month)[1]
    calendar_days = tuple(
        _day_range(date(selected_date.year, selected_date.month, day), zone)
        for day in range(1, days_in_month + 1)
    )
    return DashboardQueryRequest(
        selected_day=_day_range(selected_date, zone),
        calendar_days=calendar_days,
        limit=limit,
    )


def _day_range(local_date: date, time_zone: QTimeZone) -> DashboardDayRange:
    local_start = QDateTime(
        QDate(local_date.year, local_date.month, local_date.day),
        QTime(0, 0),
        time_zone,
    )
    local_end = local_start.addDays(1)
    if not local_start.isValid() or not local_end.isValid():
        raise ValueError("local calendar day cannot be represented in the time zone.")
    return DashboardDayRange(
        local_date=local_date,
        start_utc=datetime.fromtimestamp(local_start.toSecsSinceEpoch(), UTC),
        end_utc=datetime.fromtimestamp(local_end.toSecsSinceEpoch(), UTC),
    )


__all__ = ["build_dashboard_query_request"]
