from __future__ import annotations

from datetime import UTC, datetime
from math import ceil

from sqlalchemy import Engine, and_, case, exists, func, or_, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import aliased

from game_translator.application.dashboard import (
    DELETED_PROFILE_LABEL,
    DashboardCalendarDay,
    DashboardDayRange,
    DashboardPerformance,
    DashboardQueryRequest,
    DashboardSessionEntry,
    DashboardSnapshot,
    DashboardSummary,
    DashboardTranscriptEntry,
    DashboardVocabularyEntry,
    DashboardVocabularyOrigin,
)
from game_translator.domain.learning import LearningDetailStatus, LearningEventType
from game_translator.domain.models import RelatedRelation
from game_translator.domain.translation import LearningItemKind
from game_translator.infrastructure.persistence.models import (
    GameProfileRecord,
    LearningEventRecord,
    LearningItemRecord,
    LearningItemRelationRecord,
    PerformanceMetricRecord,
    SentenceLearningItemRecord,
    SentenceRecord,
    TranslationRequestRecord,
    TranslationSessionRecord,
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class SqlAlchemyDashboardRepository:
    """Read-only Phase 17 projection over the durable learning tables."""

    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        self._engine = engine

    def load(self, request: DashboardQueryRequest) -> DashboardSnapshot:
        if not isinstance(request, DashboardQueryRequest):
            raise TypeError("request must be DashboardQueryRequest.")
        with self._engine.connect() as connection:
            connection.exec_driver_sql("BEGIN")
            try:
                sentence_count, session_count, difficult_count = self._activity_counts(
                    connection,
                    request.selected_day,
                )
                summary = DashboardSummary(
                    sentence_count=sentence_count,
                    session_count=session_count,
                    unknown_item_count=self._unknown_count(
                        connection,
                        request.selected_day,
                    ),
                    difficult_sentence_count=difficult_count,
                )
                performance = self._performance(connection, request.selected_day)
                calendar_days = tuple(
                    self._calendar_day(connection, day)
                    for day in request.calendar_days
                )
                sessions = self._sessions(
                    connection,
                    request.selected_day,
                    request.limit,
                )
                transcript = self._transcript(
                    connection,
                    request.selected_day,
                    request.limit,
                    only_difficult=False,
                )
                difficult_sentences = self._transcript(
                    connection,
                    request.selected_day,
                    request.limit,
                    only_difficult=True,
                )
                vocabulary = self._vocabulary(
                    connection,
                    request.selected_day,
                    request.limit,
                )
            finally:
                connection.rollback()
        return DashboardSnapshot(
            selected_day=request.selected_day,
            summary=summary,
            performance=performance,
            calendar_days=calendar_days,
            sessions=sessions,
            transcript=transcript,
            vocabulary=vocabulary,
            difficult_sentences=difficult_sentences,
        )

    @staticmethod
    def _difficult_exists():
        return exists(
            select(LearningEventRecord.id).where(
                LearningEventRecord.sentence_id == SentenceRecord.id,
                LearningEventRecord.event_type
                == LearningEventType.SENTENCE_DIFFICULT.value,
            )
        )

    @classmethod
    def _activity_counts(
        cls,
        connection: Connection,
        day: DashboardDayRange,
    ) -> tuple[int, int, int]:
        difficult = cls._difficult_exists()
        row = connection.execute(
            select(
                func.count(SentenceRecord.id),
                func.count(func.distinct(TranslationRequestRecord.session_id)),
                func.coalesce(func.sum(case((difficult, 1), else_=0)), 0),
            )
            .join(
                TranslationRequestRecord,
                TranslationRequestRecord.id
                == SentenceRecord.translation_request_id,
            )
            .where(TranslationRequestRecord.request_type == "FAST")
            .where(SentenceRecord.created_at >= day.start_utc)
            .where(SentenceRecord.created_at < day.end_utc)
        ).one()
        return int(row[0]), int(row[1]), int(row[2])

    @staticmethod
    def _latest_mark_type():
        latest_order = (
            select(func.max(LearningEventRecord.event_order))
            .where(
                LearningEventRecord.sentence_learning_item_id
                == SentenceLearningItemRecord.id,
                LearningEventRecord.event_type.in_(
                    (
                        LearningEventType.MARKED_UNKNOWN.value,
                        LearningEventType.UNMARKED.value,
                    )
                ),
            )
            .correlate(SentenceLearningItemRecord)
            .scalar_subquery()
        )
        return (
            select(LearningEventRecord.event_type)
            .where(LearningEventRecord.event_order == latest_order)
            .correlate(SentenceLearningItemRecord)
            .scalar_subquery()
        )

    @classmethod
    def _unknown_count(
        cls,
        connection: Connection,
        day: DashboardDayRange,
    ) -> int:
        count = connection.execute(
            select(func.count(SentenceLearningItemRecord.id))
            .join(
                SentenceRecord,
                SentenceRecord.id == SentenceLearningItemRecord.sentence_id,
            )
            .where(SentenceRecord.created_at >= day.start_utc)
            .where(SentenceRecord.created_at < day.end_utc)
            .where(
                SentenceLearningItemRecord.detail_status
                != LearningDetailStatus.RELATED.value
            )
            .where(
                cls._latest_mark_type()
                == LearningEventType.MARKED_UNKNOWN.value
            )
        ).scalar_one()
        return int(count)

    @classmethod
    def _calendar_day(
        cls,
        connection: Connection,
        day: DashboardDayRange,
    ) -> DashboardCalendarDay:
        sentence_count, session_count, difficult_count = cls._activity_counts(
            connection,
            day,
        )
        return DashboardCalendarDay(
            local_date=day.local_date,
            sentence_count=sentence_count,
            session_count=session_count,
            difficult_sentence_count=difficult_count,
        )

    @staticmethod
    def _performance(
        connection: Connection,
        day: DashboardDayRange,
    ) -> DashboardPerformance:
        rows = connection.execute(
            select(
                PerformanceMetricRecord.total_stage1_ms,
                PerformanceMetricRecord.cache_hit,
            )
            .join(
                TranslationRequestRecord,
                TranslationRequestRecord.id
                == PerformanceMetricRecord.translation_request_id,
            )
            .where(TranslationRequestRecord.request_type == "FAST")
            .where(PerformanceMetricRecord.total_stage1_ms.is_not(None))
            .where(PerformanceMetricRecord.created_at >= day.start_utc)
            .where(PerformanceMetricRecord.created_at < day.end_utc)
            .order_by(
                PerformanceMetricRecord.total_stage1_ms.asc(),
                PerformanceMetricRecord.id.asc(),
            )
        ).all()
        sample_count = len(rows)
        if not rows:
            return DashboardPerformance(None, None, None, 0)
        timings = [float(row[0]) for row in rows]
        p95_index = ceil(0.95 * sample_count) - 1
        return DashboardPerformance(
            average_total_stage1_ms=sum(timings) / sample_count,
            p95_total_stage1_ms=timings[p95_index],
            cache_hit_ratio=sum(bool(row[1]) for row in rows) / sample_count,
            sample_count=sample_count,
        )

    @staticmethod
    def _sessions(
        connection: Connection,
        day: DashboardDayRange,
        limit: int,
    ) -> tuple[DashboardSessionEntry, ...]:
        latest_sentence = func.max(SentenceRecord.created_at).label("latest_sentence")
        rows = connection.execute(
            select(
                TranslationSessionRecord.id,
                TranslationSessionRecord.game_profile_id,
                func.coalesce(
                    GameProfileRecord.name,
                    DELETED_PROFILE_LABEL,
                ).label("profile_name"),
                TranslationSessionRecord.started_at,
                TranslationSessionRecord.ended_at,
                func.count(SentenceRecord.id).label("sentence_count"),
                latest_sentence,
            )
            .join(
                TranslationRequestRecord,
                TranslationRequestRecord.session_id == TranslationSessionRecord.id,
            )
            .join(
                SentenceRecord,
                SentenceRecord.translation_request_id
                == TranslationRequestRecord.id,
            )
            .outerjoin(
                GameProfileRecord,
                GameProfileRecord.id == TranslationSessionRecord.game_profile_id,
            )
            .where(TranslationRequestRecord.request_type == "FAST")
            .where(SentenceRecord.created_at >= day.start_utc)
            .where(SentenceRecord.created_at < day.end_utc)
            .group_by(
                TranslationSessionRecord.id,
                TranslationSessionRecord.game_profile_id,
                GameProfileRecord.name,
                TranslationSessionRecord.started_at,
                TranslationSessionRecord.ended_at,
            )
            .order_by(latest_sentence.desc(), TranslationSessionRecord.id.desc())
            .limit(limit)
        ).all()
        return tuple(
            DashboardSessionEntry(
                session_id=row.id,
                game_profile_id=row.game_profile_id,
                profile_name=row.profile_name,
                started_at=_as_utc(row.started_at),
                ended_at=None if row.ended_at is None else _as_utc(row.ended_at),
                sentence_count=int(row.sentence_count),
            )
            for row in rows
        )

    @classmethod
    def _transcript(
        cls,
        connection: Connection,
        day: DashboardDayRange,
        limit: int,
        *,
        only_difficult: bool,
    ) -> tuple[DashboardTranscriptEntry, ...]:
        difficult = cls._difficult_exists()
        statement = (
            select(
                SentenceRecord.id.label("sentence_id"),
                TranslationRequestRecord.session_id,
                func.coalesce(
                    GameProfileRecord.name,
                    DELETED_PROFILE_LABEL,
                ).label("profile_name"),
                SentenceRecord.source_text,
                SentenceRecord.translation,
                SentenceRecord.created_at,
                difficult.label("is_difficult"),
            )
            .join(
                TranslationRequestRecord,
                TranslationRequestRecord.id
                == SentenceRecord.translation_request_id,
            )
            .join(
                TranslationSessionRecord,
                TranslationSessionRecord.id == TranslationRequestRecord.session_id,
            )
            .outerjoin(
                GameProfileRecord,
                GameProfileRecord.id == TranslationSessionRecord.game_profile_id,
            )
            .where(TranslationRequestRecord.request_type == "FAST")
            .where(SentenceRecord.created_at >= day.start_utc)
            .where(SentenceRecord.created_at < day.end_utc)
        )
        if only_difficult:
            statement = statement.where(difficult)
        rows = connection.execute(
            statement.order_by(
                SentenceRecord.created_at.desc(),
                SentenceRecord.id.desc(),
            ).limit(limit)
        ).all()
        return tuple(
            DashboardTranscriptEntry(
                sentence_id=row.sentence_id,
                session_id=row.session_id,
                profile_name=row.profile_name,
                source_text=row.source_text,
                translation=row.translation,
                created_at=_as_utc(row.created_at),
                is_difficult=bool(row.is_difficult),
            )
            for row in rows
        )

    @classmethod
    def _vocabulary(
        cls,
        connection: Connection,
        day: DashboardDayRange,
        limit: int,
    ) -> tuple[DashboardVocabularyEntry, ...]:
        origin_event = aliased(LearningEventRecord)
        relation_type = (
            select(LearningItemRelationRecord.relation_type)
            .where(
                LearningItemRelationRecord.related_learning_item_id
                == LearningItemRecord.id,
                LearningItemRelationRecord.source_sentence_id == SentenceRecord.id,
            )
            .order_by(
                LearningItemRelationRecord.created_at.desc(),
                LearningItemRelationRecord.id.desc(),
            )
            .limit(1)
            .correlate(LearningItemRecord, SentenceRecord)
            .scalar_subquery()
        )
        relation_difference = (
            select(LearningItemRelationRecord.difference)
            .where(
                LearningItemRelationRecord.related_learning_item_id
                == LearningItemRecord.id,
                LearningItemRelationRecord.source_sentence_id == SentenceRecord.id,
            )
            .order_by(
                LearningItemRelationRecord.created_at.desc(),
                LearningItemRelationRecord.id.desc(),
            )
            .limit(1)
            .correlate(LearningItemRecord, SentenceRecord)
            .scalar_subquery()
        )
        rows = connection.execute(
            select(
                SentenceLearningItemRecord.id.label("sentence_learning_item_id"),
                SentenceLearningItemRecord.sentence_id,
                SentenceLearningItemRecord.learning_item_id,
                LearningItemRecord.kind,
                SentenceLearningItemRecord.surface_text,
                SentenceLearningItemRecord.meaning_in_context,
                SentenceLearningItemRecord.explanation_in_context,
                SentenceLearningItemRecord.detail_status,
                cls._latest_mark_type().label("latest_mark_type"),
                relation_type.label("relation_type"),
                relation_difference.label("difference"),
                origin_event.created_at.label("created_at"),
                origin_event.event_order.label("event_order"),
            )
            .join(
                SentenceRecord,
                SentenceRecord.id == SentenceLearningItemRecord.sentence_id,
            )
            .join(
                LearningItemRecord,
                LearningItemRecord.id
                == SentenceLearningItemRecord.learning_item_id,
            )
            .join(
                origin_event,
                and_(
                    origin_event.sentence_learning_item_id
                    == SentenceLearningItemRecord.id,
                    or_(
                        and_(
                            SentenceLearningItemRecord.detail_status
                            == LearningDetailStatus.RELATED.value,
                            origin_event.event_type
                            == LearningEventType.DISCOVERED_RELATED.value,
                        ),
                        and_(
                            SentenceLearningItemRecord.detail_status
                            != LearningDetailStatus.RELATED.value,
                            origin_event.event_type
                            == LearningEventType.ENCOUNTERED.value,
                        ),
                    ),
                ),
            )
            .where(SentenceRecord.created_at >= day.start_utc)
            .where(SentenceRecord.created_at < day.end_utc)
            .order_by(
                origin_event.created_at.desc(),
                origin_event.event_order.desc(),
                SentenceLearningItemRecord.id.desc(),
            )
            .limit(limit)
        ).all()
        entries: list[DashboardVocabularyEntry] = []
        for row in rows:
            related = row.detail_status == LearningDetailStatus.RELATED.value
            entries.append(
                DashboardVocabularyEntry(
                    sentence_learning_item_id=row.sentence_learning_item_id,
                    sentence_id=row.sentence_id,
                    learning_item_id=row.learning_item_id,
                    kind=LearningItemKind(row.kind),
                    surface_text=row.surface_text,
                    meaning_in_context=row.meaning_in_context,
                    explanation_in_context=row.explanation_in_context,
                    origin=(
                        DashboardVocabularyOrigin.RELATED
                        if related
                        else DashboardVocabularyOrigin.DIRECT
                    ),
                    is_unknown=(
                        not related
                        and row.latest_mark_type
                        == LearningEventType.MARKED_UNKNOWN.value
                    ),
                    relation_type=(
                        RelatedRelation(row.relation_type) if related else None
                    ),
                    difference=row.difference if related else None,
                    created_at=_as_utc(row.created_at),
                )
            )
        return tuple(entries)


__all__ = ["SqlAlchemyDashboardRepository"]
