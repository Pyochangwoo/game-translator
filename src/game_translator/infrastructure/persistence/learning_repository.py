from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import Engine, func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from game_translator.application.learning_persistence import (
    FastPersistenceOutcome,
    FastTranslationPersistence,
    LearningEventCommand,
    RetryableLearningPersistenceError,
)
from game_translator.application.translation_cache import (
    CACHE_KEY_VERSION,
    CacheWrite,
    DetailCacheDescriptor,
    TranslationCacheKind,
)
from game_translator.domain.context import normalize_context_text
from game_translator.domain.learning import (
    LearningDetailStatus,
    LearningEventType,
    LearningRelationGeneratedBy,
    normalize_learning_text,
)
from game_translator.domain.translation import (
    LearningItemKind,
    Stage1Item,
    Stage1Result,
    Stage2Result,
    TranslationCorrelation,
    TranslationResult,
    TranslationStage,
)
from game_translator.infrastructure.persistence.models import (
    LearningEventRecord,
    LearningItemRecord,
    LearningItemRelationRecord,
    OcrRegionRecord,
    PerformanceMetricRecord,
    SentenceLearningItemRecord,
    SentenceRecord,
    TranslationCacheRecord,
    TranslationRequestRecord,
    TranslationSessionRecord,
)

_FAST_PROMPT_VERSION = "rosetta-plain-v1"
_FAST_SCHEMA_VERSION = "plain-v1"
_STAGE1_PROMPT_VERSION = "structured-stage1-v1"
_STAGE1_SCHEMA_VERSION = "stage1-v1"
_STAGE2_PROMPT_VERSION = "structured-stage2-v1"
_STAGE2_SCHEMA_VERSION = "stage2-v1"


@dataclass(frozen=True, slots=True)
class _FastRequestLineage:
    provider: str
    model: str
    context_hash: str | None
    glossary_id: str | None
    glossary_version: int | None
    glossary_normalization_version: str | None
    glossary_selection_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class _SentenceItem:
    id: str
    sentence_id: str
    learning_item_id: str
    surface_text: str
    meaning_in_context: str
    explanation_in_context: str | None
    display_order: int
    detail_status: str


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_id() -> str:
    return str(uuid4())


class SqlAlchemyLearningRepository:
    """Phase 13 SQLite UoW; every public call is exactly one transaction."""

    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], datetime] = _utc_now,
        id_factory: Callable[[], str] = _new_id,
    ) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        if not callable(clock) or not callable(id_factory):
            raise TypeError("clock and id_factory must be callable.")
        self._engine = engine
        self._clock = clock
        self._id_factory = id_factory

    def record_fast(self, record: FastTranslationPersistence) -> FastPersistenceOutcome:
        if not isinstance(record, FastTranslationPersistence):
            raise TypeError("record must be FastTranslationPersistence.")
        result = record.result
        source_text = result.source_text
        translation = result.translation
        if source_text is None or translation is None:
            raise ValueError("successful fast persistence text is unavailable.")
        correlation = result.correlation
        correlated = correlation.regions[0]
        completed_at = self._now()
        started_at = completed_at - timedelta(
            milliseconds=result.timings.total_stage1_ms
        )
        context_hash = (
            None
            if record.context_selection is None
            else record.context_selection.context_hash
        )
        glossary = result.glossary_selection
        normalized_text = normalize_context_text(source_text)
        sentence_hash = sha256(normalized_text.encode("utf-8")).hexdigest()
        resolved_source = result.resolved_text_source or record.requested_text_source

        with self._transaction() as connection:
            self._upsert_session(
                connection,
                session_id=correlation.session_id,
                game_id=record.game_id,
                profile_id=record.profile_id,
                started_at=started_at,
            )
            if self._is_recent_duplicate(
                connection,
                record,
                normalized_text=normalized_text,
                translation=translation,
                context_hash=context_hash,
                completed_at=completed_at,
            ):
                return FastPersistenceOutcome.DUPLICATE
            inserted_request = connection.execute(
                sqlite_insert(TranslationRequestRecord)
                .values(
                    id=correlation.request_id,
                    session_id=correlation.session_id,
                    capture_group_id=correlation.capture_group_id,
                    request_type="FAST",
                    status="SUCCEEDED",
                    provider=record.provider,
                    model=record.model,
                    context_hash=context_hash,
                    prompt_version=_FAST_PROMPT_VERSION,
                    schema_version=_FAST_SCHEMA_VERSION,
                    glossary_id=None if glossary is None else glossary.glossary_id,
                    glossary_version=None if glossary is None else glossary.version,
                    glossary_normalization_version=(
                        None if glossary is None else glossary.normalization_version
                    ),
                    glossary_selection_fingerprint=(
                        None if glossary is None else glossary.fingerprint
                    ),
                    requested_text_source=record.requested_text_source.value,
                    resolved_text_source=resolved_source.value,
                    text_source_fallback_used=result.text_source_fallback_used,
                    started_at=started_at,
                    completed_at=completed_at,
                    error_code=None,
                )
                .on_conflict_do_nothing(index_elements=[TranslationRequestRecord.id])
            ).rowcount
            if not inserted_request:
                self._verify_fast_request(connection, record)

            inserted_sentence = connection.execute(
                sqlite_insert(SentenceRecord)
                .values(
                    id=correlated.sentence_id,
                    translation_request_id=correlation.request_id,
                    region_id=correlated.region_id,
                    source_text=source_text,
                    normalized_text=normalized_text,
                    translation=translation,
                    sentence_hash=sentence_hash,
                    context_hash=context_hash,
                    created_at=completed_at,
                )
                .on_conflict_do_nothing(index_elements=[SentenceRecord.id])
            ).rowcount
            if not inserted_sentence:
                self._verify_sentence(
                    connection,
                    sentence_id=correlated.sentence_id,
                    request_id=correlation.request_id,
                    region_id=correlated.region_id,
                    normalized_text=normalized_text,
                    translation=translation,
                )

            timings = result.timings
            connection.execute(
                sqlite_insert(PerformanceMetricRecord)
                .values(
                    id=self._id(),
                    translation_request_id=correlation.request_id,
                    hotkey_ms=None,
                    text_source_ms=timings.text_source_ms,
                    capture_ms=timings.capture_ms,
                    crop_ms=timings.crop_ms,
                    preprocess_ms=timings.preprocess_ms,
                    ocr_ms=timings.ocr_ms,
                    model_load_ms=timings.model_load_ms,
                    glossary_ms=timings.glossary_ms,
                    context_build_ms=None,
                    queue_wait_ms=None,
                    prompt_eval_ms=None,
                    stage1_first_token_ms=timings.stage1_first_token_ms,
                    stage1_first_preview_ms=timings.stage1_first_preview_ms,
                    generated_tokens=None,
                    tokens_per_second=None,
                    stage1_ai_ms=timings.stage1_ai_ms,
                    stage2_ai_ms=None,
                    validation_ms=timings.validation_ms,
                    overlay_ms=None,
                    total_stage1_ms=timings.total_stage1_ms,
                    cache_hit=result.cache_hit,
                    vram_used_mb=None,
                    created_at=completed_at,
                )
                .on_conflict_do_nothing(
                    index_elements=[PerformanceMetricRecord.translation_request_id]
                )
            )
        return FastPersistenceOutcome.ADDED

    def commit_enrichment(
        self,
        correlation: TranslationCorrelation,
        result: TranslationResult,
    ) -> None:
        if not isinstance(correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(result, (Stage1Result, Stage2Result)):
            raise TypeError("result must be Stage1Result or Stage2Result.")
        if (correlation.stage is TranslationStage.STAGE_1) != isinstance(
            result,
            Stage1Result,
        ):
            raise ValueError("enrichment result must match its correlation stage.")
        completed_at = self._now()
        with self._transaction() as connection:
            lineage = self._load_lineage(connection, correlation)
            if any(request != lineage[0] for request in lineage[1:]):
                raise ValueError(
                    "fast request lineage differs across the structured batch."
                )
            self._insert_structured_request(
                connection,
                correlation,
                lineage[0],
                completed_at,
            )
            if isinstance(result, Stage1Result):
                self._commit_stage1(
                    connection,
                    correlation,
                    result,
                    completed_at,
                )
            else:
                self._commit_stage2(
                    connection,
                    correlation,
                    result,
                    completed_at,
                )

    def append_event(self, command: LearningEventCommand) -> None:
        if not isinstance(command, LearningEventCommand):
            raise TypeError("command must be LearningEventCommand.")
        with self._transaction() as connection:
            item_id = command.sentence_learning_item_id
            sentence_id = command.sentence_id
            if item_id is not None:
                exists = connection.execute(
                    select(SentenceLearningItemRecord.id).where(
                        SentenceLearningItemRecord.id == item_id
                    )
                ).scalar_one_or_none()
            else:
                exists = connection.execute(
                    select(SentenceRecord.id).where(SentenceRecord.id == sentence_id)
                ).scalar_one_or_none()
            if exists is None:
                raise ValueError("learning event target does not exist.")
            if item_id is not None and command.event_type in {
                LearningEventType.MARKED_UNKNOWN,
                LearningEventType.UNMARKED,
            }:
                latest = connection.execute(
                    select(LearningEventRecord.event_type)
                    .where(LearningEventRecord.sentence_learning_item_id == item_id)
                    .where(
                        LearningEventRecord.event_type.in_(
                            (
                                LearningEventType.MARKED_UNKNOWN.value,
                                LearningEventType.UNMARKED.value,
                            )
                        )
                    )
                    .order_by(LearningEventRecord.event_order.desc())
                    .limit(1)
                ).scalar_one_or_none()
                if latest == command.event_type.value:
                    return
            self._append_event(connection, command, self._now())

    def close_session(self, session_id: str, *, ended_at: datetime) -> None:
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError("session_id must be non-empty text.")
        resolved_ended_at = self._utc(ended_at)
        with self._transaction() as connection:
            connection.execute(
                update(TranslationSessionRecord)
                .where(TranslationSessionRecord.id == session_id)
                .where(TranslationSessionRecord.ended_at.is_(None))
                .values(ended_at=resolved_ended_at)
            )

    def lookup_cache(
        self,
        cache_kind: TranslationCacheKind,
        cache_key: str,
    ) -> str | None:
        if not isinstance(cache_kind, TranslationCacheKind):
            raise TypeError("cache_kind must be TranslationCacheKind.")
        if (
            not isinstance(cache_key, str)
            or len(cache_key) != 64
            or any(character not in "0123456789abcdef" for character in cache_key)
        ):
            raise ValueError("cache_key must be a lowercase SHA-256 digest.")
        with self._transaction() as connection:
            return self._lookup_cache(connection, cache_kind, cache_key)

    def store_cache(self, write: CacheWrite) -> None:
        if not isinstance(write, CacheWrite):
            raise TypeError("write must be CacheWrite.")
        with self._transaction() as connection:
            self._store_cache(connection, write)

    def lookup_detail_cache(self, descriptor: DetailCacheDescriptor) -> str | None:
        if not isinstance(descriptor, DetailCacheDescriptor):
            raise TypeError("descriptor must be DetailCacheDescriptor.")
        with self._transaction() as connection:
            write = self._detail_cache_write(connection, descriptor, "{}")
            return self._lookup_cache(
                connection,
                descriptor.cache_kind,
                write.cache_key,
            )

    def store_detail_cache(
        self,
        descriptor: DetailCacheDescriptor,
        result_json: str,
    ) -> None:
        if not isinstance(descriptor, DetailCacheDescriptor):
            raise TypeError("descriptor must be DetailCacheDescriptor.")
        if not isinstance(result_json, str) or not result_json.strip():
            raise ValueError("result_json must be non-empty text.")
        with self._transaction() as connection:
            self._store_cache(
                connection,
                self._detail_cache_write(connection, descriptor, result_json),
            )

    @contextmanager
    def _transaction(self) -> Iterator[Connection]:
        with self._engine.connect() as connection:
            try:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                yield connection
                connection.commit()
            except OperationalError as error:
                connection.rollback()
                raise RetryableLearningPersistenceError(
                    "learning database transaction could not acquire or retain the writer lock."
                ) from error
            except BaseException:
                connection.rollback()
                raise

    def _upsert_session(
        self,
        connection: Connection,
        *,
        session_id: str,
        game_id: str,
        profile_id: str,
        started_at: datetime,
    ) -> None:
        inserted = connection.execute(
            sqlite_insert(TranslationSessionRecord)
            .values(
                id=session_id,
                game_id=game_id,
                game_profile_id=profile_id,
                started_at=started_at,
                ended_at=None,
            )
            .on_conflict_do_nothing(index_elements=[TranslationSessionRecord.id])
        ).rowcount
        if inserted:
            return
        existing = connection.execute(
            select(
                TranslationSessionRecord.game_id,
                TranslationSessionRecord.game_profile_id,
                TranslationSessionRecord.ended_at,
            ).where(TranslationSessionRecord.id == session_id)
        ).one()
        if tuple(existing) != (game_id, profile_id, None):
            raise ValueError("stored session identity conflicts with the active Profile.")

    @staticmethod
    def _is_recent_duplicate(
        connection: Connection,
        record: FastTranslationPersistence,
        *,
        normalized_text: str,
        translation: str,
        context_hash: str | None,
        completed_at: datetime,
    ) -> bool:
        row = connection.execute(
            select(
                SentenceRecord.normalized_text,
                SentenceRecord.translation,
                TranslationRequestRecord.context_hash,
                TranslationRequestRecord.completed_at,
            )
            .join(
                TranslationRequestRecord,
                TranslationRequestRecord.id == SentenceRecord.translation_request_id,
            )
            .where(TranslationRequestRecord.session_id == record.result.correlation.session_id)
            .where(TranslationRequestRecord.request_type == "FAST")
            .where(SentenceRecord.region_id == record.result.correlation.regions[0].region_id)
            .order_by(TranslationRequestRecord.completed_at.desc())
            .limit(1)
        ).one_or_none()
        if row is None or row[1] != translation or row[2] != context_hash:
            return False
        recent_at = row[3]
        if recent_at.tzinfo is None or recent_at.utcoffset() is None:
            recent_at = recent_at.replace(tzinfo=UTC)
        if recent_at < completed_at - timedelta(seconds=1.5):
            return False
        return (
            row[0] == normalized_text
            or SequenceMatcher(None, row[0], normalized_text).ratio() >= 0.985
        )

    @staticmethod
    def _verify_fast_request(
        connection: Connection,
        record: FastTranslationPersistence,
    ) -> None:
        correlation = record.result.correlation
        existing = connection.execute(
            select(
                TranslationRequestRecord.session_id,
                TranslationRequestRecord.capture_group_id,
                TranslationRequestRecord.request_type,
                TranslationRequestRecord.status,
                TranslationRequestRecord.provider,
                TranslationRequestRecord.model,
            ).where(TranslationRequestRecord.id == correlation.request_id)
        ).one()
        expected = (
            correlation.session_id,
            correlation.capture_group_id,
            "FAST",
            "SUCCEEDED",
            record.provider,
            record.model,
        )
        if tuple(existing) != expected:
            raise ValueError("stored fast request conflicts with its correlation.")

    @staticmethod
    def _verify_sentence(
        connection: Connection,
        *,
        sentence_id: str,
        request_id: str,
        region_id: str,
        normalized_text: str,
        translation: str,
    ) -> None:
        existing = connection.execute(
            select(
                SentenceRecord.translation_request_id,
                SentenceRecord.region_id,
                SentenceRecord.normalized_text,
                SentenceRecord.translation,
            ).where(SentenceRecord.id == sentence_id)
        ).one()
        if tuple(existing) != (request_id, region_id, normalized_text, translation):
            raise ValueError("stored sentence conflicts with its correlation.")

    @staticmethod
    def _load_lineage(
        connection: Connection,
        correlation: TranslationCorrelation,
    ) -> tuple[_FastRequestLineage, ...]:
        requests: list[_FastRequestLineage] = []
        for correlated in correlation.regions:
            fast_request_row = connection.execute(
                select(
                    TranslationRequestRecord.provider,
                    TranslationRequestRecord.model,
                    TranslationRequestRecord.context_hash,
                    TranslationRequestRecord.glossary_id,
                    TranslationRequestRecord.glossary_version,
                    TranslationRequestRecord.glossary_normalization_version,
                    TranslationRequestRecord.glossary_selection_fingerprint,
                )
                .join(
                    SentenceRecord,
                    SentenceRecord.translation_request_id
                    == TranslationRequestRecord.id,
                )
                .where(SentenceRecord.id == correlated.sentence_id)
                .where(SentenceRecord.region_id == correlated.region_id)
                .where(TranslationRequestRecord.session_id == correlation.session_id)
                .where(
                    TranslationRequestRecord.capture_group_id
                    == correlation.capture_group_id
                )
                .where(TranslationRequestRecord.request_type == "FAST")
            ).one_or_none()
            if fast_request_row is None:
                raise ValueError("fast sentence lineage is not durable.")
            requests.append(_FastRequestLineage(*fast_request_row))
        return tuple(requests)

    @staticmethod
    def _insert_structured_request(
        connection: Connection,
        correlation: TranslationCorrelation,
        fast_request: _FastRequestLineage,
        completed_at: datetime,
    ) -> None:
        stage1 = correlation.stage is TranslationStage.STAGE_1
        request_type = "STRUCTURED_STAGE_1" if stage1 else "STRUCTURED_STAGE_2"
        prompt_version = _STAGE1_PROMPT_VERSION if stage1 else _STAGE2_PROMPT_VERSION
        schema_version = _STAGE1_SCHEMA_VERSION if stage1 else _STAGE2_SCHEMA_VERSION
        inserted = connection.execute(
            sqlite_insert(TranslationRequestRecord)
            .values(
                id=correlation.request_id,
                session_id=correlation.session_id,
                capture_group_id=correlation.capture_group_id,
                request_type=request_type,
                status="SUCCEEDED",
                provider=fast_request.provider,
                model=fast_request.model,
                context_hash=fast_request.context_hash,
                prompt_version=prompt_version,
                schema_version=schema_version,
                glossary_id=fast_request.glossary_id,
                glossary_version=fast_request.glossary_version,
                glossary_normalization_version=(
                    fast_request.glossary_normalization_version
                ),
                glossary_selection_fingerprint=(
                    fast_request.glossary_selection_fingerprint
                ),
                requested_text_source=None,
                resolved_text_source=None,
                text_source_fallback_used=False,
                started_at=completed_at,
                completed_at=completed_at,
                error_code=None,
            )
            .on_conflict_do_nothing(index_elements=[TranslationRequestRecord.id])
        ).rowcount
        if inserted:
            return
        existing = connection.execute(
            select(
                TranslationRequestRecord.session_id,
                TranslationRequestRecord.capture_group_id,
                TranslationRequestRecord.request_type,
                TranslationRequestRecord.status,
            ).where(TranslationRequestRecord.id == correlation.request_id)
        ).one()
        if tuple(existing) != (
            correlation.session_id,
            correlation.capture_group_id,
            request_type,
            "SUCCEEDED",
        ):
            raise ValueError("stored structured request conflicts with its correlation.")

    def _commit_stage1(
        self,
        connection: Connection,
        correlation: TranslationCorrelation,
        result: Stage1Result,
        created_at: datetime,
    ) -> None:
        by_region = {region.region_id: region for region in result.regions}
        if set(by_region) != {region.region_id for region in correlation.regions}:
            raise ValueError("Stage 1 result Region lineage does not match persistence.")
        for correlated in correlation.regions:
            sentence_translation = connection.execute(
                select(SentenceRecord.translation).where(
                    SentenceRecord.id == correlated.sentence_id
                )
            ).scalar_one()
            stage1_region = by_region[correlated.region_id]
            if stage1_region.translation != sentence_translation:
                raise ValueError("Stage 1 translation differs from the durable sentence.")
            item_ids = tuple(item.item_id for item in stage1_region.items)
            if len(item_ids) != len(set(item_ids)) or not set(item_ids).issubset(
                correlated.item_ids
            ):
                raise ValueError("Stage 1 item lineage does not match persistence.")
            for display_order, item in enumerate(stage1_region.items):
                common_id = self._learning_item_id(connection, item, created_at)
                inserted = connection.execute(
                    sqlite_insert(SentenceLearningItemRecord)
                    .values(
                        id=item.item_id,
                        sentence_id=correlated.sentence_id,
                        learning_item_id=common_id,
                        surface_text=item.surface_text,
                        meaning_in_context=item.meaning,
                        explanation_in_context=None,
                        display_order=display_order,
                        detail_status=LearningDetailStatus.PENDING.value,
                    )
                    .on_conflict_do_nothing(
                        index_elements=[SentenceLearningItemRecord.id]
                    )
                ).rowcount
                if inserted:
                    self._append_event(
                        connection,
                        LearningEventCommand(
                            LearningEventType.ENCOUNTERED,
                            sentence_learning_item_id=item.item_id,
                        ),
                        created_at,
                    )
                else:
                    self._verify_stage1_item(connection, correlated.sentence_id, item)

    def _commit_stage2(
        self,
        connection: Connection,
        correlation: TranslationCorrelation,
        result: Stage2Result,
        created_at: datetime,
    ) -> None:
        details = {detail.item_id: detail for detail in result.details}
        expected_ids = tuple(
            item_id for region in correlation.regions for item_id in region.item_ids
        )
        if set(details) != set(expected_ids):
            raise ValueError("Stage 2 item lineage does not match persistence.")
        sentence_by_item: dict[str, str] = {}
        for correlated in correlation.regions:
            for item_id in correlated.item_ids:
                sentence_by_item[item_id] = correlated.sentence_id
        for item_id in expected_ids:
            detail = details[item_id]
            direct_row = connection.execute(
                select(
                    SentenceLearningItemRecord.id,
                    SentenceLearningItemRecord.sentence_id,
                    SentenceLearningItemRecord.learning_item_id,
                    SentenceLearningItemRecord.surface_text,
                    SentenceLearningItemRecord.meaning_in_context,
                    SentenceLearningItemRecord.explanation_in_context,
                    SentenceLearningItemRecord.display_order,
                    SentenceLearningItemRecord.detail_status,
                ).where(
                    SentenceLearningItemRecord.id == item_id
                )
            ).one_or_none()
            direct = None if direct_row is None else _SentenceItem(*direct_row)
            if direct is None or direct.sentence_id != sentence_by_item[item_id]:
                raise ValueError("Stage 2 direct learning item is not durable.")
            if direct.surface_text != detail.surface_text:
                raise ValueError("Stage 2 surface text differs from Stage 1.")
            if direct.detail_status == LearningDetailStatus.PENDING.value:
                connection.execute(
                    update(SentenceLearningItemRecord)
                    .where(SentenceLearningItemRecord.id == item_id)
                    .values(
                        explanation_in_context=detail.explanation,
                        detail_status=LearningDetailStatus.COMPLETE.value,
                    )
                )
                self._append_event(
                    connection,
                    LearningEventCommand(
                        LearningEventType.DETAIL_GENERATED,
                        sentence_learning_item_id=item_id,
                    ),
                    created_at,
                )
            elif (
                direct.detail_status != LearningDetailStatus.COMPLETE.value
                or direct.explanation_in_context != detail.explanation
            ):
                raise ValueError("stored Stage 2 detail conflicts with the result.")
            for related in detail.related_items:
                self._commit_related_item(
                    connection,
                    direct,
                    related.surface_text,
                    related.meaning,
                    related.relation.value,
                    related.difference,
                    created_at,
                )

    def _commit_related_item(
        self,
        connection: Connection,
        direct: _SentenceItem,
        surface_text: str,
        meaning: str,
        relation_type: str,
        difference: str,
        created_at: datetime,
    ) -> None:
        related_item = Stage1Item(
            item_id=self._id(),
            kind=LearningItemKind.EXPRESSION,
            surface_text=surface_text,
            meaning=meaning,
        )
        common_id = self._learning_item_id(connection, related_item, created_at)
        related_context_row = connection.execute(
            select(
                SentenceLearningItemRecord.id,
                SentenceLearningItemRecord.sentence_id,
                SentenceLearningItemRecord.learning_item_id,
                SentenceLearningItemRecord.surface_text,
                SentenceLearningItemRecord.meaning_in_context,
                SentenceLearningItemRecord.explanation_in_context,
                SentenceLearningItemRecord.display_order,
                SentenceLearningItemRecord.detail_status,
            ).where(
                SentenceLearningItemRecord.sentence_id == direct.sentence_id,
                SentenceLearningItemRecord.learning_item_id == common_id,
            )
        ).one_or_none()
        related_context = (
            None
            if related_context_row is None
            else _SentenceItem(*related_context_row)
        )
        if related_context is None:
            display_order = (
                connection.execute(
                    select(func.max(SentenceLearningItemRecord.display_order)).where(
                        SentenceLearningItemRecord.sentence_id == direct.sentence_id
                    )
                ).scalar_one_or_none()
                or 0
            ) + 1
            related_context = _SentenceItem(
                id=related_item.item_id,
                sentence_id=direct.sentence_id,
                learning_item_id=common_id,
                surface_text=surface_text,
                meaning_in_context=meaning,
                explanation_in_context=None,
                display_order=display_order,
                detail_status=LearningDetailStatus.RELATED.value,
            )
            connection.execute(
                sqlite_insert(SentenceLearningItemRecord).values(
                    id=related_context.id,
                    sentence_id=related_context.sentence_id,
                    learning_item_id=related_context.learning_item_id,
                    surface_text=related_context.surface_text,
                    meaning_in_context=related_context.meaning_in_context,
                    explanation_in_context=None,
                    display_order=related_context.display_order,
                    detail_status=related_context.detail_status,
                )
            )
            self._append_event(
                connection,
                LearningEventCommand(
                    LearningEventType.DISCOVERED_RELATED,
                    sentence_learning_item_id=related_context.id,
                ),
                created_at,
            )
        elif (
            related_context.meaning_in_context != meaning
            or related_context.surface_text != surface_text
        ):
            raise ValueError("stored related item conflicts with Stage 2.")

        existing_relation = connection.execute(
            select(
                LearningItemRelationRecord.meaning_in_context,
                LearningItemRelationRecord.difference,
            ).where(
                LearningItemRelationRecord.source_learning_item_id
                == direct.learning_item_id,
                LearningItemRelationRecord.related_learning_item_id == common_id,
                LearningItemRelationRecord.relation_type == relation_type,
                LearningItemRelationRecord.source_sentence_id == direct.sentence_id,
            )
        ).one_or_none()
        if existing_relation is None:
            connection.execute(
                sqlite_insert(LearningItemRelationRecord).values(
                    id=self._id(),
                    source_learning_item_id=direct.learning_item_id,
                    related_learning_item_id=common_id,
                    relation_type=relation_type,
                    meaning_in_context=meaning,
                    difference=difference,
                    source_sentence_id=direct.sentence_id,
                    generated_by=LearningRelationGeneratedBy.AI_STAGE_2.value,
                    created_at=created_at,
                )
            )
        elif (
            existing_relation[0] != meaning
            or existing_relation[1] != difference
        ):
            raise ValueError("stored learning relation conflicts with Stage 2.")

    def _learning_item_id(
        self,
        connection: Connection,
        item: Stage1Item,
        now: datetime,
    ) -> str:
        normalized = normalize_learning_text(item.surface_text)
        candidate_id = self._id()
        connection.execute(
            sqlite_insert(LearningItemRecord)
            .values(
                id=candidate_id,
                kind=item.kind.value,
                normalized_text=normalized,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(
                index_elements=[
                    LearningItemRecord.kind,
                    LearningItemRecord.normalized_text,
                ]
            )
        )
        stored_id = connection.execute(
            select(LearningItemRecord.id).where(
                LearningItemRecord.kind == item.kind.value,
                LearningItemRecord.normalized_text == normalized,
            )
        ).scalar_one()
        return stored_id

    @staticmethod
    def _verify_stage1_item(
        connection: Connection,
        sentence_id: str,
        item: Stage1Item,
    ) -> None:
        existing = connection.execute(
            select(
                SentenceLearningItemRecord.sentence_id,
                SentenceLearningItemRecord.surface_text,
                SentenceLearningItemRecord.meaning_in_context,
            ).where(SentenceLearningItemRecord.id == item.item_id)
        ).one()
        if tuple(existing) != (sentence_id, item.surface_text, item.meaning):
            raise ValueError("stored Stage 1 item conflicts with its correlation.")

    def _append_event(
        self,
        connection: Connection,
        command: LearningEventCommand,
        created_at: datetime,
    ) -> None:
        current_order = connection.execute(
            select(func.max(LearningEventRecord.event_order))
        ).scalar_one_or_none()
        event_order = 1 if current_order is None else current_order + 1
        connection.execute(
            sqlite_insert(LearningEventRecord).values(
                id=self._id(),
                event_order=event_order,
                sentence_learning_item_id=command.sentence_learning_item_id,
                sentence_id=command.sentence_id,
                event_type=command.event_type.value,
                created_at=created_at,
            )
        )

    def _lookup_cache(
        self,
        connection: Connection,
        cache_kind: TranslationCacheKind,
        cache_key: str,
    ) -> str | None:
        row = connection.execute(
            select(
                TranslationCacheRecord.id,
                TranslationCacheRecord.result_json,
                TranslationCacheRecord.hit_count,
            ).where(
                TranslationCacheRecord.cache_key == cache_key,
                TranslationCacheRecord.cache_kind == cache_kind.value,
            )
        ).one_or_none()
        if row is None:
            return None
        connection.execute(
            update(TranslationCacheRecord)
            .where(TranslationCacheRecord.id == row[0])
            .values(last_used_at=self._now(), hit_count=row[2] + 1)
        )
        return row[1]

    def _store_cache(self, connection: Connection, write: CacheWrite) -> None:
        now = self._now()
        inserted = connection.execute(
            sqlite_insert(TranslationCacheRecord)
            .values(
                id=self._id(),
                cache_key=write.cache_key,
                cache_kind=write.cache_kind.value,
                result_json=write.result_json,
                provider=write.provider,
                model=write.model,
                prompt_version=write.prompt_version,
                schema_version=write.schema_version,
                glossary_id=write.glossary_id,
                glossary_version=write.glossary_version,
                created_at=now,
                last_used_at=now,
                hit_count=0,
            )
            .on_conflict_do_nothing(index_elements=[TranslationCacheRecord.cache_key])
        ).rowcount
        if inserted:
            return
        existing = connection.execute(
            select(
                TranslationCacheRecord.cache_kind,
                TranslationCacheRecord.result_json,
                TranslationCacheRecord.provider,
                TranslationCacheRecord.model,
                TranslationCacheRecord.prompt_version,
                TranslationCacheRecord.schema_version,
                TranslationCacheRecord.glossary_id,
                TranslationCacheRecord.glossary_version,
            ).where(TranslationCacheRecord.cache_key == write.cache_key)
        ).one()
        expected = (
            write.cache_kind.value,
            write.result_json,
            write.provider,
            write.model,
            write.prompt_version,
            write.schema_version,
            write.glossary_id,
            write.glossary_version,
        )
        if tuple(existing) != expected:
            raise ValueError("stored translation cache row conflicts with its key.")

    def _detail_cache_write(
        self,
        connection: Connection,
        descriptor: DetailCacheDescriptor,
        result_json: str,
    ) -> CacheWrite:
        dimensions: list[dict[str, object]] = []
        lineage: tuple[object, ...] | None = None
        for correlated in descriptor.correlation.regions:
            row = connection.execute(
                select(
                    TranslationSessionRecord.game_profile_id,
                    OcrRegionRecord.region_type,
                    SentenceRecord.normalized_text,
                    SentenceRecord.translation,
                    TranslationRequestRecord.provider,
                    TranslationRequestRecord.model,
                    TranslationRequestRecord.context_hash,
                    TranslationRequestRecord.glossary_id,
                    TranslationRequestRecord.glossary_version,
                    TranslationRequestRecord.glossary_normalization_version,
                    TranslationRequestRecord.glossary_selection_fingerprint,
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
                .join(OcrRegionRecord, OcrRegionRecord.id == SentenceRecord.region_id)
                .where(SentenceRecord.id == correlated.sentence_id)
                .where(SentenceRecord.region_id == correlated.region_id)
                .where(TranslationRequestRecord.request_type == "FAST")
            ).one_or_none()
            if row is None or row[0] is None:
                raise ValueError("durable fast lineage cannot produce a cache key.")
            current_lineage = tuple(row[4:])
            if lineage is None:
                lineage = current_lineage
            elif current_lineage != lineage:
                raise ValueError("detail cache lineage differs across Regions.")
            dimension: dict[str, object] = {
                "profile_id": row[0],
                "region_type": row[1],
                "source_text": row[2],
                "translation": row[3],
                "context_hash": row[6] or "NO_CONTEXT",
            }
            if descriptor.cache_kind is TranslationCacheKind.DETAIL_STAGE_2:
                items: list[dict[str, object]] = []
                for item_id in correlated.item_ids:
                    item_row = connection.execute(
                        select(
                            LearningItemRecord.kind,
                            SentenceLearningItemRecord.surface_text,
                            SentenceLearningItemRecord.meaning_in_context,
                        )
                        .join(
                            LearningItemRecord,
                            LearningItemRecord.id
                            == SentenceLearningItemRecord.learning_item_id,
                        )
                        .where(SentenceLearningItemRecord.id == item_id)
                        .where(
                            SentenceLearningItemRecord.sentence_id
                            == correlated.sentence_id
                        )
                    ).one_or_none()
                    if item_row is None:
                        raise ValueError(
                            "durable Stage 1 lineage cannot produce a Detail cache key."
                        )
                    items.append(
                        {
                            "kind": item_row[0],
                            "surface_text": item_row[1],
                            "meaning": item_row[2],
                        }
                    )
                dimension["items"] = items
            dimensions.append(dimension)
        if lineage is None:
            raise ValueError("detail cache requires durable Region lineage.")
        provider, model, _context, glossary_id, glossary_version, gloss_norm, gloss_fp = (
            lineage
        )
        key_payload = {
            "key_version": CACHE_KEY_VERSION,
            "kind": descriptor.cache_kind.value,
            "regions": dimensions,
            "provider": provider,
            "model": model,
            "temperature": descriptor.temperature,
            "max_new_tokens": descriptor.max_new_tokens,
            "prompt_version": descriptor.prompt_version,
            "schema_version": descriptor.schema_version,
            "glossary": {
                "id": glossary_id,
                "version": glossary_version,
                "normalization_version": gloss_norm,
                "selection_fingerprint": gloss_fp,
            },
        }
        cache_key = sha256(
            json.dumps(
                key_payload,
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        return CacheWrite(
            cache_key=cache_key,
            cache_kind=descriptor.cache_kind,
            result_json=result_json,
            provider=str(provider),
            model=str(model),
            prompt_version=descriptor.prompt_version,
            schema_version=descriptor.schema_version,
            glossary_id=None if glossary_id is None else str(glossary_id),
            glossary_version=(
                None if glossary_version is None else int(glossary_version)
            ),
        )

    def _now(self) -> datetime:
        value = self._clock()
        if not isinstance(value, datetime):
            raise TypeError("clock must return a datetime.")
        return self._utc(value)

    def _id(self) -> str:
        value = self._id_factory()
        if not isinstance(value, str) or not value.strip():
            raise ValueError("id_factory must return non-empty text.")
        return value

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if not isinstance(value, datetime):
            raise TypeError("value must be a datetime.")
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


__all__ = ["SqlAlchemyLearningRepository"]
