from __future__ import annotations

from threading import current_thread

import pytest

from game_translator.application.learning_persistence import (
    FastPersistenceOutcome,
    LearningEventCommand,
    RetryableLearningPersistenceError,
    SerializedLearningWriter,
)
from game_translator.domain.learning import LearningEventType
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    TranslationCorrelation,
    TranslationStage,
)


def _stage1() -> tuple[TranslationCorrelation, Stage1Result]:
    correlation = TranslationCorrelation(
        request_id="structured-1",
        capture_group_id="group-1",
        session_id="session-1",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("region-1", "sentence-1", ("item-1",)),),
    )
    return correlation, Stage1Result(
        (
            Stage1RegionResult(
                "region-1",
                "번역",
                (
                    Stage1Item(
                        "item-1",
                        LearningItemKind.WORD,
                        "word",
                        "단어",
                    ),
                ),
            ),
        )
    )


class _Repository:
    def __init__(self) -> None:
        self.commit_attempts = 0
        self.thread_names: list[str] = []
        self.events: list[LearningEventType] = []
        self.event_commands: list[LearningEventCommand] = []

    def record_fast(self, record) -> FastPersistenceOutcome:
        del record
        return FastPersistenceOutcome.ADDED

    def commit_enrichment(self, correlation, result) -> None:
        del correlation, result
        self.commit_attempts += 1
        self.thread_names.append(current_thread().name)
        if self.commit_attempts < 3:
            raise RetryableLearningPersistenceError("locked")

    def append_event(self, command) -> None:
        self.thread_names.append(current_thread().name)
        self.events.append(command.event_type)
        self.event_commands.append(command)

    def close_session(self, session_id, *, ended_at) -> None:
        del session_id, ended_at

    def lookup_cache(self, cache_kind, cache_key):
        del cache_kind, cache_key
        return None

    def store_cache(self, write) -> None:
        del write

    def lookup_detail_cache(self, descriptor):
        del descriptor
        return None

    def store_detail_cache(self, descriptor, result_json) -> None:
        del descriptor, result_json


def test_serialized_writer_retries_and_drains_user_events() -> None:
    repository = _Repository()
    errors: list[tuple[str, str]] = []
    writer = SerializedLearningWriter(
        repository,
        retry_delay_seconds=0.001,
        on_error=lambda operation, error: errors.append(
            (operation, type(error).__name__)
        ),
    )
    writer.start()
    correlation, result = _stage1()

    writer.commit(correlation, result)
    assert writer.append_item_selection("item-1", checked=True)
    assert writer.append_item_selection("item-1", checked=False)
    assert writer.close()

    assert repository.commit_attempts == 3
    assert repository.events == [
        LearningEventType.MARKED_UNKNOWN,
        LearningEventType.UNMARKED,
    ]
    assert set(repository.thread_names) == {"learning-db-writer"}
    assert errors == []


def test_record_sentence_difficult_waits_for_serial_writer() -> None:
    repository = _Repository()
    writer = SerializedLearningWriter(repository)
    writer.start()

    writer.record_sentence_difficult("sentence-1")

    assert repository.event_commands == [
        LearningEventCommand(
            LearningEventType.SENTENCE_DIFFICULT,
            sentence_id="sentence-1",
        )
    ]
    assert repository.thread_names == ["learning-db-writer"]
    assert writer.close()


def test_record_sentence_difficult_validates_input_and_writer_lifecycle() -> None:
    repository = _Repository()
    writer = SerializedLearningWriter(repository)

    with pytest.raises(ValueError, match="sentence_id must be non-empty"):
        writer.record_sentence_difficult("  ")
    with pytest.raises(RuntimeError, match="not started"):
        writer.record_sentence_difficult("sentence-1")

    writer.start()
    assert writer.close()

    with pytest.raises(RuntimeError, match="closed"):
        writer.record_sentence_difficult("sentence-1")
