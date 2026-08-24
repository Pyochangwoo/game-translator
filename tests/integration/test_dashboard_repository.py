from __future__ import annotations

import threading
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy import insert

from game_translator.application.dashboard import (
    DELETED_PROFILE_LABEL,
    DashboardDayRange,
    DashboardQueryRequest,
    DashboardVocabularyOrigin,
)
from game_translator.domain.models import NormalizedRect, RegionType, RelatedRelation
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.translation import LearningItemKind
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyDashboardRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    initialize_database,
)
from game_translator.infrastructure.persistence.models import (
    LearningEventRecord,
    LearningItemRecord,
    LearningItemRelationRecord,
    PerformanceMetricRecord,
    SentenceLearningItemRecord,
    SentenceRecord,
    TranslationRequestRecord,
    TranslationSessionRecord,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
REGION_ID = "33333333-3333-4333-8333-333333333333"
SELECTED_START = datetime(2026, 8, 23, 15, tzinfo=UTC)
SELECTED_END = datetime(2026, 8, 24, 15, tzinfo=UTC)


def _profile() -> GameProfile:
    created = SELECTED_START - timedelta(days=30)
    region = OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Dashboard Test",
        name="Live Profile",
        matcher=WindowMatcher("game.exe", "Game", r"\AGame\Z"),
        default_region_id=REGION_ID,
        regions=(region,),
        created_at=created,
        updated_at=created,
    )


def _day(local_day: date, start: datetime) -> DashboardDayRange:
    return DashboardDayRange(local_day, start, start + timedelta(days=1))


def _request(
    request_id: str,
    session_id: str,
    completed_at: datetime,
    *,
    request_type: str = "FAST",
) -> dict[str, object]:
    return {
        "id": request_id,
        "session_id": session_id,
        "capture_group_id": f"capture-{request_id}",
        "request_type": request_type,
        "status": "SUCCEEDED",
        "provider": "OPENAI_COMPATIBLE_EXTERNAL",
        "model": "rosetta-test",
        "context_hash": None,
        "prompt_version": "test-v1",
        "schema_version": "test-v1",
        "glossary_id": None,
        "glossary_version": None,
        "glossary_normalization_version": None,
        "glossary_selection_fingerprint": None,
        "requested_text_source": "SCREEN_OCR",
        "resolved_text_source": "SCREEN_OCR",
        "text_source_fallback_used": False,
        "started_at": completed_at - timedelta(milliseconds=10),
        "completed_at": completed_at,
        "error_code": None,
    }


def _sentence(
    sentence_id: str,
    request_id: str,
    created_at: datetime,
) -> dict[str, object]:
    source = f"Source {sentence_id}"
    return {
        "id": sentence_id,
        "translation_request_id": request_id,
        "region_id": None,
        "source_text": source,
        "normalized_text": source.casefold(),
        "translation": f"번역 {sentence_id}",
        "sentence_hash": sha256(source.casefold().encode()).hexdigest(),
        "context_hash": None,
        "created_at": created_at,
    }


def _metric(
    request_id: str,
    total_ms: float,
    cache_hit: bool,
    created_at: datetime,
) -> dict[str, object]:
    return {
        "id": f"metric-{request_id}",
        "translation_request_id": request_id,
        "hotkey_ms": None,
        "text_source_ms": 0.0,
        "capture_ms": 1.0,
        "crop_ms": 1.0,
        "preprocess_ms": 1.0,
        "ocr_ms": 1.0,
        "model_load_ms": 0.0,
        "glossary_ms": 0.0,
        "context_build_ms": None,
        "queue_wait_ms": None,
        "prompt_eval_ms": None,
        "stage1_first_token_ms": 2.0,
        "stage1_first_preview_ms": 3.0,
        "generated_tokens": None,
        "tokens_per_second": None,
        "stage1_ai_ms": 4.0,
        "stage2_ai_ms": None,
        "validation_ms": 1.0,
        "overlay_ms": None,
        "total_stage1_ms": total_ms,
        "cache_hit": cache_hit,
        "vram_used_mb": None,
        "created_at": created_at,
    }


def _query_request(*, limit: int = 100) -> DashboardQueryRequest:
    previous = _day(date(2026, 8, 23), SELECTED_START - timedelta(days=1))
    selected = _day(date(2026, 8, 24), SELECTED_START)
    following = _day(date(2026, 8, 25), SELECTED_END)
    return DashboardQueryRequest(selected, (previous, selected, following), limit)


def _seed_dashboard(engine) -> None:
    SqlAlchemyProfileRepository(engine).save(_profile())
    before = SELECTED_START - timedelta(microseconds=1)
    middle = SELECTED_START + timedelta(hours=15)
    latest = SELECTED_END - timedelta(hours=1)
    at_end = SELECTED_END
    fast_rows = (
        ("request-before", "session-a", "sentence-before", before, 5.0, False),
        ("request-old", "session-a", "sentence-old", SELECTED_START, 10.0, False),
        ("request-mid", "session-a", "sentence-mid", middle, 20.0, True),
        ("request-a", "session-a", "sentence-a", latest, 30.0, True),
        ("request-z", "session-z", "sentence-z", latest, 40.0, False),
        ("request-end", "session-z", "sentence-end", at_end, 50.0, True),
    )
    structured_time = SELECTED_START + timedelta(hours=2)
    with engine.begin() as connection:
        connection.execute(
            insert(TranslationSessionRecord),
            [
                {
                    "id": "session-a",
                    "game_id": GAME_ID,
                    "game_profile_id": PROFILE_ID,
                    "started_at": SELECTED_START - timedelta(hours=2),
                    "ended_at": None,
                },
                {
                    "id": "session-z",
                    "game_id": GAME_ID,
                    "game_profile_id": None,
                    "started_at": SELECTED_START - timedelta(hours=1),
                    "ended_at": SELECTED_END,
                },
            ],
        )
        connection.execute(
            insert(TranslationRequestRecord),
            [
                *[
                    _request(request_id, session_id, created_at)
                    for request_id, session_id, _, created_at, _, _ in fast_rows
                ],
                _request(
                    "request-structured",
                    "session-a",
                    structured_time,
                    request_type="STRUCTURED_STAGE_1",
                ),
            ],
        )
        connection.execute(
            insert(SentenceRecord),
            [
                _sentence(sentence_id, request_id, created_at)
                for request_id, _, sentence_id, created_at, _, _ in fast_rows
            ],
        )
        connection.execute(
            insert(PerformanceMetricRecord),
            [
                *[
                    _metric(request_id, total_ms, cache_hit, created_at)
                    for request_id, _, _, created_at, total_ms, cache_hit in fast_rows
                ],
                _metric("request-structured", 999.0, True, structured_time),
            ],
        )
        connection.execute(
            insert(LearningItemRecord),
            [
                {
                    "id": "learning-direct-unknown",
                    "kind": LearningItemKind.WORD.value,
                    "normalized_text": "gate",
                    "created_at": latest,
                    "updated_at": latest,
                },
                {
                    "id": "learning-direct-known",
                    "kind": LearningItemKind.EXPRESSION.value,
                    "normalized_text": "open the gate",
                    "created_at": latest,
                    "updated_at": latest,
                },
                {
                    "id": "learning-related",
                    "kind": LearningItemKind.EXPRESSION.value,
                    "normalized_text": "unlock the gate",
                    "created_at": latest,
                    "updated_at": latest,
                },
            ],
        )
        connection.execute(
            insert(SentenceLearningItemRecord),
            [
                {
                    "id": "sli-direct-unknown",
                    "sentence_id": "sentence-a",
                    "learning_item_id": "learning-direct-unknown",
                    "surface_text": "gate",
                    "meaning_in_context": "문",
                    "explanation_in_context": "통과해야 하는 문이다.",
                    "display_order": 0,
                    "detail_status": "COMPLETE",
                },
                {
                    "id": "sli-direct-known",
                    "sentence_id": "sentence-a",
                    "learning_item_id": "learning-direct-known",
                    "surface_text": "open the gate",
                    "meaning_in_context": "문을 열다",
                    "explanation_in_context": None,
                    "display_order": 1,
                    "detail_status": "PENDING",
                },
                {
                    "id": "sli-related",
                    "sentence_id": "sentence-a",
                    "learning_item_id": "learning-related",
                    "surface_text": "unlock the gate",
                    "meaning_in_context": "문의 잠금을 풀다",
                    "explanation_in_context": None,
                    "display_order": 2,
                    "detail_status": "RELATED",
                },
            ],
        )
        connection.execute(
            insert(LearningItemRelationRecord),
            {
                "id": "relation-1",
                "source_learning_item_id": "learning-direct-known",
                "related_learning_item_id": "learning-related",
                "relation_type": RelatedRelation.ALTERNATIVE_EXPRESSION.value,
                "meaning_in_context": "문의 잠금을 풀다",
                "difference": "unlock은 잠금 해제를 강조한다.",
                "source_sentence_id": "sentence-a",
                "generated_by": "AI_STAGE_2",
                "created_at": latest + timedelta(seconds=7),
            },
        )
        item_events = [
            (1, "sli-direct-unknown", "ENCOUNTERED", 1),
            (2, "sli-direct-unknown", "MARKED_UNKNOWN", 2),
            (3, "sli-direct-unknown", "DETAIL_GENERATED", 3),
            (4, "sli-direct-known", "ENCOUNTERED", 4),
            (5, "sli-direct-known", "MARKED_UNKNOWN", 5),
            (6, "sli-direct-known", "UNMARKED", 6),
            (7, "sli-related", "DISCOVERED_RELATED", 7),
            (8, "sli-related", "MARKED_UNKNOWN", 8),
        ]
        connection.execute(
            insert(LearningEventRecord),
            [
                {
                    "id": f"event-{event_order}",
                    "event_order": event_order,
                    "sentence_learning_item_id": item_id,
                    "sentence_id": None,
                    "event_type": event_type,
                    "created_at": latest + timedelta(seconds=seconds),
                }
                for event_order, item_id, event_type, seconds in item_events
            ]
            + [
                {
                    "id": "event-9",
                    "event_order": 9,
                    "sentence_learning_item_id": None,
                    "sentence_id": "sentence-old",
                    "event_type": "SENTENCE_DIFFICULT",
                    "created_at": latest + timedelta(seconds=9),
                },
                {
                    "id": "event-10",
                    "event_order": 10,
                    "sentence_learning_item_id": None,
                    "sentence_id": "sentence-z",
                    "event_type": "SENTENCE_DIFFICULT",
                    "created_at": latest + timedelta(seconds=10),
                },
            ],
        )


def test_dashboard_repository_returns_explicit_empty_state(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "empty-dashboard.db")
    initialize_database(engine)
    snapshot = SqlAlchemyDashboardRepository(engine).load(_query_request())

    assert snapshot.summary.sentence_count == 0
    assert snapshot.summary.session_count == 0
    assert snapshot.performance.sample_count == 0
    assert snapshot.performance.average_total_stage1_ms is None
    assert [day.sentence_count for day in snapshot.calendar_days] == [0, 0, 0]
    assert snapshot.sessions == ()
    assert snapshot.transcript == ()
    assert snapshot.vocabulary == ()
    assert snapshot.difficult_sentences == ()
    engine.dispose()


def test_dashboard_repository_projects_date_events_related_and_fast_metrics(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "dashboard.db")
    initialize_database(engine)
    _seed_dashboard(engine)

    repository = SqlAlchemyDashboardRepository(engine)
    snapshot = repository.load(_query_request())

    assert snapshot.summary.sentence_count == 4
    assert snapshot.summary.session_count == 2
    assert snapshot.summary.unknown_item_count == 1
    assert snapshot.summary.difficult_sentence_count == 2
    assert snapshot.performance.sample_count == 4
    assert snapshot.performance.average_total_stage1_ms == pytest.approx(25.0)
    assert snapshot.performance.p95_total_stage1_ms == pytest.approx(40.0)
    assert snapshot.performance.cache_hit_ratio == pytest.approx(0.5)

    assert [day.sentence_count for day in snapshot.calendar_days] == [1, 4, 1]
    assert [day.session_count for day in snapshot.calendar_days] == [1, 2, 1]
    assert [day.difficult_sentence_count for day in snapshot.calendar_days] == [
        0,
        2,
        0,
    ]
    assert [entry.session_id for entry in snapshot.sessions] == [
        "session-z",
        "session-a",
    ]
    assert snapshot.sessions[0].profile_name == DELETED_PROFILE_LABEL
    assert snapshot.sessions[1].profile_name == "Live Profile"
    assert [entry.sentence_id for entry in snapshot.transcript] == [
        "sentence-z",
        "sentence-a",
        "sentence-mid",
        "sentence-old",
    ]
    assert [entry.sentence_id for entry in snapshot.difficult_sentences] == [
        "sentence-z",
        "sentence-old",
    ]

    assert [entry.origin for entry in snapshot.vocabulary] == [
        DashboardVocabularyOrigin.RELATED,
        DashboardVocabularyOrigin.DIRECT,
        DashboardVocabularyOrigin.DIRECT,
    ]
    by_id = {
        entry.sentence_learning_item_id: entry for entry in snapshot.vocabulary
    }
    assert by_id["sli-direct-unknown"].is_unknown is True
    assert by_id["sli-direct-known"].is_unknown is False
    assert by_id["sli-related"].is_unknown is False
    assert (
        by_id["sli-related"].relation_type
        is RelatedRelation.ALTERNATIVE_EXPRESSION
    )
    assert by_id["sli-related"].difference == "unlock은 잠금 해제를 강조한다."

    limited = repository.load(_query_request(limit=2))
    assert [entry.sentence_id for entry in limited.transcript] == [
        "sentence-z",
        "sentence-a",
    ]
    assert len(limited.sessions) == 2
    assert len(limited.vocabulary) == 2
    engine.dispose()


def test_dashboard_repository_keeps_one_snapshot_while_writer_commits(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "dashboard-snapshot.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    first_summary_read = threading.Event()
    release_reader = threading.Event()
    snapshots = []
    errors: list[BaseException] = []

    class BlockingDashboardRepository(SqlAlchemyDashboardRepository):
        blocked = False

        @classmethod
        def _activity_counts(cls, connection, day):
            counts = super()._activity_counts(connection, day)
            if not cls.blocked:
                cls.blocked = True
                first_summary_read.set()
                if not release_reader.wait(timeout=5):
                    raise TimeoutError("snapshot test writer did not finish")
            return counts

    def load_snapshot() -> None:
        try:
            snapshots.append(
                BlockingDashboardRepository(engine).load(_query_request())
            )
        except BaseException as error:
            errors.append(error)

    reader = threading.Thread(target=load_snapshot)
    reader.start()
    try:
        assert first_summary_read.wait(timeout=5)
        created_at = SELECTED_START + timedelta(hours=1)
        with engine.begin() as connection:
            connection.execute(
                insert(TranslationSessionRecord),
                {
                    "id": "concurrent-session",
                    "game_id": GAME_ID,
                    "game_profile_id": None,
                    "started_at": created_at,
                    "ended_at": None,
                },
            )
            connection.execute(
                insert(TranslationRequestRecord),
                _request("concurrent-request", "concurrent-session", created_at),
            )
            connection.execute(
                insert(SentenceRecord),
                _sentence("concurrent-sentence", "concurrent-request", created_at),
            )
    finally:
        release_reader.set()
        reader.join(timeout=5)

    assert not reader.is_alive()
    assert errors == []
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert snapshot.summary.sentence_count == 0
    assert snapshot.transcript == ()
    assert all(day.sentence_count == 0 for day in snapshot.calendar_days)

    fresh = SqlAlchemyDashboardRepository(engine).load(_query_request())
    assert fresh.summary.sentence_count == 1
    assert [entry.sentence_id for entry in fresh.transcript] == [
        "concurrent-sentence"
    ]
    engine.dispose()
