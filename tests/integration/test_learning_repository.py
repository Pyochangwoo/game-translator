from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import text

from game_translator.application.learning_persistence import (
    FastPersistenceOutcome,
    FastTranslationPersistence,
    LearningEventCommand,
)
from game_translator.application.translation_cache import (
    DetailCacheDescriptor,
    FastCacheScope,
    TranslationCacheKind,
    build_fast_cache_write,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
)
from game_translator.domain.learning import LearningEventType
from game_translator.domain.models import NormalizedRect, RegionType, RelatedRelation
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import TextSourceKind
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    RelatedItem,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyLearningRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    initialize_database,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
REGION_ID = "33333333-3333-4333-8333-333333333333"


def _profile() -> GameProfile:
    now = datetime(2026, 8, 24, tzinfo=UTC)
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
        game_name="Learning Test",
        name="Learning Test",
        matcher=WindowMatcher("game.exe", "Learning Game", r"\ALearning Game\Z"),
        default_region_id=REGION_ID,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def _fast(sentence_id: str, request_id: str, translation: str) -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=TranslationCorrelation(
            request_id=request_id,
            capture_group_id=f"group-{sentence_id}",
            session_id="session-1",
            stage=TranslationStage.STAGE_1,
            regions=(RegionSentenceCorrelation(REGION_ID, sentence_id),),
        ),
        source_text="Take the lantern.",
        translation=translation,
        mean_confidence=0.99,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            text_source_ms=0.1,
            capture_ms=0.2,
            crop_ms=0.1,
            preprocess_ms=0.1,
            ocr_ms=1.0,
            stage1_first_token_ms=2.0,
            stage1_ai_ms=3.0,
            validation_ms=0.1,
            total_stage1_ms=4.5,
        ),
        resolved_text_source=TextSourceKind.SCREEN_OCR,
    )


def _persist_fast(repository: SqlAlchemyLearningRepository, result) -> FastPersistenceOutcome:
    return repository.record_fast(
        FastTranslationPersistence(
            profile_id=PROFILE_ID,
            game_id=GAME_ID,
            region_type=RegionType.DIALOGUE,
            requested_text_source=TextSourceKind.SCREEN_OCR,
            provider="OPENAI_COMPATIBLE_EXTERNAL",
            model="rosetta-test",
            result=result,
        )
    )


def test_learning_repository_preserves_context_and_orders_events(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "learning.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile(), make_active=True)
    repository = SqlAlchemyLearningRepository(engine)

    first_fast = _fast("sentence-1", "fast-1", "등불을 가져가.")
    assert _persist_fast(repository, first_fast) is FastPersistenceOutcome.ADDED
    assert _persist_fast(
        repository,
        _fast("sentence-duplicate", "fast-duplicate", "등불을 가져가."),
    ) is FastPersistenceOutcome.DUPLICATE
    stage1_correlation = TranslationCorrelation(
        request_id="structured-1",
        capture_group_id="group-sentence-1",
        session_id="session-1",
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation(REGION_ID, "sentence-1", ("item-1",)),
        ),
    )
    repository.commit_enrichment(
        stage1_correlation,
        Stage1Result(
            (
                Stage1RegionResult(
                    REGION_ID,
                    "등불을 가져가.",
                    (
                        Stage1Item(
                            "item-1",
                            LearningItemKind.WORD,
                            "lantern",
                            "휴대용 등불",
                        ),
                    ),
                ),
            )
        ),
    )
    stage2_correlation = TranslationCorrelation(
        request_id="structured-2",
        capture_group_id="group-sentence-1",
        session_id="session-1",
        stage=TranslationStage.STAGE_2,
        regions=(
            RegionSentenceCorrelation(REGION_ID, "sentence-1", ("item-1",)),
        ),
    )
    repository.commit_enrichment(
        stage2_correlation,
        Stage2Result(
            (
                Stage2Detail(
                    "item-1",
                    "lantern",
                    "게임에서 들고 이동하는 등불이다.",
                    (
                        RelatedItem(
                            "lamp",
                            "램프",
                            RelatedRelation.NEAR_SYNONYM,
                            "lamp는 더 넓은 종류의 조명이다.",
                        ),
                    ),
                ),
            )
        ),
    )

    second_fast = _fast("sentence-2", "fast-2", "랜턴을 챙겨.")
    _persist_fast(repository, second_fast)
    repository.commit_enrichment(
        TranslationCorrelation(
            request_id="structured-3",
            capture_group_id="group-sentence-2",
            session_id="session-1",
            stage=TranslationStage.STAGE_1,
            regions=(
                RegionSentenceCorrelation(REGION_ID, "sentence-2", ("item-2",)),
            ),
        ),
        Stage1Result(
            (
                Stage1RegionResult(
                    REGION_ID,
                    "랜턴을 챙겨.",
                    (
                        Stage1Item(
                            "item-2",
                            LearningItemKind.WORD,
                            "Lantern",
                            "게임 장비 랜턴",
                        ),
                    ),
                ),
            )
        ),
    )
    repository.append_event(
        LearningEventCommand(
            LearningEventType.MARKED_UNKNOWN,
            sentence_learning_item_id="item-1",
        )
    )
    fast_cache_write = build_fast_cache_write(
        FastCacheScope(
            PROFILE_ID,
            RegionType.DIALOGUE,
            "OPENAI_COMPATIBLE_EXTERNAL",
            "rosetta-test",
        ),
        "Take the lantern.",
        "등불을 가져가.",
        context_selection=None,
        glossary_selection=None,
    )
    repository.store_cache(fast_cache_write)
    assert repository.lookup_cache(
        TranslationCacheKind.FAST,
        fast_cache_write.cache_key,
    ) == fast_cache_write.result_json
    detail_descriptor = DetailCacheDescriptor(
        stage1_correlation,
        TranslationCacheKind.DETAIL_STAGE_1,
        0.7,
        1_024,
        "structured-stage1-v1",
        "stage1-v1",
    )
    repository.store_detail_cache(detail_descriptor, '{"cached":true}')
    assert repository.lookup_detail_cache(detail_descriptor) == '{"cached":true}'
    repository.append_event(
        LearningEventCommand(
            LearningEventType.UNMARKED,
            sentence_learning_item_id="item-1",
        )
    )

    with engine.connect() as connection:
        lantern_ids = connection.execute(
            text(
                "SELECT DISTINCT learning_item_id FROM sentence_learning_items "
                "WHERE surface_text IN ('lantern', 'Lantern')"
            )
        ).scalars().all()
        meanings = connection.execute(
            text(
                "SELECT meaning_in_context FROM sentence_learning_items "
                "WHERE surface_text IN ('lantern', 'Lantern') ORDER BY sentence_id"
            )
        ).scalars().all()
        events = connection.execute(
            text(
                "SELECT event_order, event_type FROM learning_events "
                "ORDER BY event_order"
            )
        ).all()
        assert len(lantern_ids) == 1
        assert meanings == ["휴대용 등불", "게임 장비 랜턴"]
        assert [row[0] for row in events] == list(range(1, len(events) + 1))
        assert [row[1] for row in events] == [
            "ENCOUNTERED",
            "DETAIL_GENERATED",
            "DISCOVERED_RELATED",
            "ENCOUNTERED",
            "MARKED_UNKNOWN",
            "UNMARKED",
        ]
        assert connection.execute(
            text("SELECT count(*) FROM learning_item_relations")
        ).scalar_one() == 1
        assert connection.execute(
            text("SELECT count(*) FROM performance_metrics")
        ).scalar_one() == 2
        assert connection.execute(
            text("SELECT sum(hit_count) FROM translation_cache")
        ).scalar_one() == 2
    engine.dispose()
