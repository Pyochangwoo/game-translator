from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import LearningItemKind

DELETED_PROFILE_LABEL = "삭제된 창 설정"


def _require_utc(value: datetime, field_name: str) -> None:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime.")
    offset = value.utcoffset()
    if offset is None:
        raise ValueError(f"{field_name} must be timezone-aware UTC.")
    if offset != timedelta(0):
        raise ValueError(f"{field_name} must be UTC.")


def _require_count(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer.")
    if value < 0:
        raise ValueError(f"{field_name} cannot be negative.")


def _require_text(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be non-empty text.")


@dataclass(frozen=True, slots=True)
class DashboardDayRange:
    local_date: date
    start_utc: datetime
    end_utc: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.local_date, date) or isinstance(
            self.local_date,
            datetime,
        ):
            raise TypeError("local_date must be a date.")
        _require_utc(self.start_utc, "start_utc")
        _require_utc(self.end_utc, "end_utc")
        if self.start_utc >= self.end_utc:
            raise ValueError("start_utc must be earlier than end_utc.")


@dataclass(frozen=True, slots=True)
class DashboardQueryRequest:
    selected_day: DashboardDayRange
    calendar_days: tuple[DashboardDayRange, ...]
    limit: int = 100

    def __post_init__(self) -> None:
        if not isinstance(self.selected_day, DashboardDayRange):
            raise TypeError("selected_day must be DashboardDayRange.")
        if not isinstance(self.calendar_days, tuple) or any(
            not isinstance(day, DashboardDayRange) for day in self.calendar_days
        ):
            raise TypeError("calendar_days must be a tuple of DashboardDayRange values.")
        local_dates = tuple(day.local_date for day in self.calendar_days)
        if len(local_dates) != len(set(local_dates)):
            raise ValueError("calendar_days cannot contain duplicate local dates.")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise TypeError("limit must be an integer.")
        if not 1 <= self.limit <= 200:
            raise ValueError("limit must be between 1 and 200.")


@dataclass(frozen=True, slots=True)
class DashboardSummary:
    sentence_count: int
    session_count: int
    unknown_item_count: int
    difficult_sentence_count: int

    def __post_init__(self) -> None:
        for field_name in (
            "sentence_count",
            "session_count",
            "unknown_item_count",
            "difficult_sentence_count",
        ):
            _require_count(getattr(self, field_name), field_name)


@dataclass(frozen=True, slots=True)
class DashboardPerformance:
    average_total_stage1_ms: float | None
    p95_total_stage1_ms: float | None
    cache_hit_ratio: float | None
    sample_count: int

    def __post_init__(self) -> None:
        _require_count(self.sample_count, "sample_count")
        metrics = (
            self.average_total_stage1_ms,
            self.p95_total_stage1_ms,
            self.cache_hit_ratio,
        )
        if self.sample_count == 0:
            if any(value is not None for value in metrics):
                raise ValueError("empty performance samples must use None metrics.")
            return
        if any(value is None for value in metrics):
            raise ValueError("non-empty performance samples require all metrics.")
        for value, field_name in (
            (self.average_total_stage1_ms, "average_total_stage1_ms"),
            (self.p95_total_stage1_ms, "p95_total_stage1_ms"),
            (self.cache_hit_ratio, "cache_hit_ratio"),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"{field_name} must be finite.")
        assert self.average_total_stage1_ms is not None
        assert self.p95_total_stage1_ms is not None
        assert self.cache_hit_ratio is not None
        if self.average_total_stage1_ms < 0 or self.p95_total_stage1_ms < 0:
            raise ValueError("latency metrics cannot be negative.")
        if not 0 <= self.cache_hit_ratio <= 1:
            raise ValueError("cache_hit_ratio must be between 0 and 1.")


@dataclass(frozen=True, slots=True)
class DashboardCalendarDay:
    local_date: date
    sentence_count: int
    session_count: int
    difficult_sentence_count: int

    def __post_init__(self) -> None:
        if not isinstance(self.local_date, date) or isinstance(
            self.local_date,
            datetime,
        ):
            raise TypeError("local_date must be a date.")
        for field_name in (
            "sentence_count",
            "session_count",
            "difficult_sentence_count",
        ):
            _require_count(getattr(self, field_name), field_name)


@dataclass(frozen=True, slots=True)
class DashboardSessionEntry:
    session_id: str
    game_profile_id: str | None
    profile_name: str
    started_at: datetime
    ended_at: datetime | None
    sentence_count: int

    def __post_init__(self) -> None:
        _require_text(self.session_id, "session_id")
        if self.game_profile_id is not None:
            _require_text(self.game_profile_id, "game_profile_id")
        _require_text(self.profile_name, "profile_name")
        _require_utc(self.started_at, "started_at")
        if self.ended_at is not None:
            _require_utc(self.ended_at, "ended_at")
            if self.ended_at < self.started_at:
                raise ValueError("ended_at cannot be earlier than started_at.")
        _require_count(self.sentence_count, "sentence_count")


@dataclass(frozen=True, slots=True)
class DashboardTranscriptEntry:
    sentence_id: str
    session_id: str
    profile_name: str
    source_text: str
    translation: str
    created_at: datetime
    is_difficult: bool

    def __post_init__(self) -> None:
        for field_name in (
            "sentence_id",
            "session_id",
            "profile_name",
            "source_text",
            "translation",
        ):
            _require_text(getattr(self, field_name), field_name)
        _require_utc(self.created_at, "created_at")
        if not isinstance(self.is_difficult, bool):
            raise TypeError("is_difficult must be a boolean.")


class DashboardVocabularyOrigin(StrEnum):
    DIRECT = "DIRECT"
    RELATED = "RELATED"


@dataclass(frozen=True, slots=True)
class DashboardVocabularyEntry:
    sentence_learning_item_id: str
    sentence_id: str
    learning_item_id: str
    kind: LearningItemKind
    surface_text: str
    meaning_in_context: str
    explanation_in_context: str | None
    origin: DashboardVocabularyOrigin
    is_unknown: bool
    relation_type: RelatedRelation | None
    difference: str | None
    created_at: datetime

    def __post_init__(self) -> None:
        for field_name in (
            "sentence_learning_item_id",
            "sentence_id",
            "learning_item_id",
            "surface_text",
            "meaning_in_context",
        ):
            _require_text(getattr(self, field_name), field_name)
        if not isinstance(self.kind, LearningItemKind):
            raise TypeError("kind must be LearningItemKind.")
        if self.explanation_in_context is not None:
            _require_text(self.explanation_in_context, "explanation_in_context")
        if not isinstance(self.origin, DashboardVocabularyOrigin):
            raise TypeError("origin must be DashboardVocabularyOrigin.")
        if not isinstance(self.is_unknown, bool):
            raise TypeError("is_unknown must be a boolean.")
        if self.origin is DashboardVocabularyOrigin.DIRECT:
            if self.relation_type is not None or self.difference is not None:
                raise ValueError("direct vocabulary cannot have relation metadata.")
        else:
            if not isinstance(self.relation_type, RelatedRelation):
                raise TypeError("related vocabulary requires RelatedRelation.")
            if self.difference is None:
                raise ValueError("related vocabulary requires difference text.")
            _require_text(self.difference, "difference")
            if self.is_unknown:
                raise ValueError("related vocabulary is not an implicit unknown item.")
        _require_utc(self.created_at, "created_at")


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    selected_day: DashboardDayRange
    summary: DashboardSummary
    performance: DashboardPerformance
    calendar_days: tuple[DashboardCalendarDay, ...]
    sessions: tuple[DashboardSessionEntry, ...]
    transcript: tuple[DashboardTranscriptEntry, ...]
    vocabulary: tuple[DashboardVocabularyEntry, ...]
    difficult_sentences: tuple[DashboardTranscriptEntry, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.selected_day, DashboardDayRange):
            raise TypeError("selected_day must be DashboardDayRange.")
        if not isinstance(self.summary, DashboardSummary):
            raise TypeError("summary must be DashboardSummary.")
        if not isinstance(self.performance, DashboardPerformance):
            raise TypeError("performance must be DashboardPerformance.")
        for values, expected_type, field_name in (
            (self.calendar_days, DashboardCalendarDay, "calendar_days"),
            (self.sessions, DashboardSessionEntry, "sessions"),
            (self.transcript, DashboardTranscriptEntry, "transcript"),
            (self.vocabulary, DashboardVocabularyEntry, "vocabulary"),
            (
                self.difficult_sentences,
                DashboardTranscriptEntry,
                "difficult_sentences",
            ),
        ):
            if not isinstance(values, tuple) or any(
                not isinstance(value, expected_type) for value in values
            ):
                raise TypeError(f"{field_name} has invalid values.")
        if any(not entry.is_difficult for entry in self.difficult_sentences):
            raise ValueError("difficult_sentences must contain difficult entries only.")


class DashboardRepository(Protocol):
    def load(self, request: DashboardQueryRequest) -> DashboardSnapshot: ...


class LearningDashboardQuery:
    def __init__(self, repository: DashboardRepository) -> None:
        if not callable(getattr(repository, "load", None)):
            raise TypeError("repository must implement the DashboardRepository contract.")
        self._repository = repository

    def load(self, request: DashboardQueryRequest) -> DashboardSnapshot:
        if not isinstance(request, DashboardQueryRequest):
            raise TypeError("request must be DashboardQueryRequest.")
        snapshot = self._repository.load(request)
        if not isinstance(snapshot, DashboardSnapshot):
            raise TypeError("dashboard repository returned an invalid snapshot.")
        return snapshot


__all__ = [
    "DELETED_PROFILE_LABEL",
    "DashboardCalendarDay",
    "DashboardDayRange",
    "DashboardPerformance",
    "DashboardQueryRequest",
    "DashboardRepository",
    "DashboardSessionEntry",
    "DashboardSnapshot",
    "DashboardSummary",
    "DashboardTranscriptEntry",
    "DashboardVocabularyEntry",
    "DashboardVocabularyOrigin",
    "LearningDashboardQuery",
]
