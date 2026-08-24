from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from threading import Event, RLock, Thread

import pytest

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatGenerationOptions,
    ChatMessage,
    ChatRole,
    GuardedCommitOutcome,
    TranslationCommitOutcome,
)
from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
    Stage2ValidationContext,
)
from game_translator.application.use_cases.translate_structured import (
    OrderedTranslationCommitSink,
    TranslateStructured,
    TranslationExecutionStatus,
)
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    StructuredOutputError,
    TextDelta,
    TranslationCorrelation,
    TranslationStage,
)


def _correlation(
    stage: TranslationStage = TranslationStage.STAGE_1,
    *,
    request_id: str = "request-1",
) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id,
        "capture-1",
        "session-1",
        stage,
        (
            RegionSentenceCorrelation(
                "dialogue",
                "sentence-1",
                ("item-1",),
            ),
        ),
    )


def _request(correlation: TranslationCorrelation) -> ChatCompletionRequest:
    return ChatCompletionRequest(
        correlation,
        (ChatMessage(ChatRole.USER, "Translate the supplied text."),),
        {"type": "object"},
    )


def _stage1() -> Stage1Result:
    return Stage1Result(
        (
            Stage1RegionResult(
                "dialogue",
                "문을 봉쇄했다.",
                (
                    Stage1Item(
                        "item-1",
                        LearningItemKind.WORD,
                        "sealed",
                        "봉쇄했다",
                    ),
                ),
            ),
        )
    )


def _stage1_context(correlation: TranslationCorrelation) -> Stage1ValidationContext:
    return Stage1ValidationContext(
        correlation,
        (Stage1RegionInput("dialogue", "They sealed the door."),),
    )


def _stage2() -> Stage2Result:
    return Stage2Result(
        (
            Stage2Detail(
                "item-1",
                "sealed",
                "이 문맥에서는 문을 봉쇄했다는 의미다.",
                (),
            ),
        )
    )


def _stage2_context(correlation: TranslationCorrelation) -> Stage2ValidationContext:
    stage1_correlation = replace(
        correlation,
        request_id=f"{correlation.request_id}-stage1",
        stage=TranslationStage.STAGE_1,
    )
    return Stage2ValidationContext(correlation, stage1_correlation, _stage1())


class FakeProvider:
    def __init__(self, streams: list[list[str] | Exception]) -> None:
        self.streams = streams
        self.requests: list[ChatCompletionRequest] = []
        self.cancellation_checks: list[Callable[[], bool]] = []

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        self.requests.append(request)
        self.cancellation_checks.append(is_cancelled)
        stream = self.streams[len(self.requests) - 1]
        if isinstance(stream, Exception):
            raise stream
        return iter(TextDelta(request.correlation, text) for text in stream)


class FakeCodec:
    def __init__(
        self,
        stage1: dict[str, Stage1Result | Exception] | None = None,
        stage2: dict[str, Stage2Result | Exception] | None = None,
    ) -> None:
        self.stage1 = stage1 or {}
        self.stage2 = stage2 or {}
        self.calls: list[tuple[TranslationStage, str]] = []
        self.stage1_region_ids: list[tuple[str, ...]] = []
        self.on_parse: Callable[[], None] | None = None

    def parse_stage1(
        self,
        text: str,
        *,
        region_ids: tuple[str, ...],
    ) -> Stage1Result:
        self.calls.append((TranslationStage.STAGE_1, text))
        self.stage1_region_ids.append(region_ids)
        if self.on_parse is not None:
            self.on_parse()
        value = self.stage1[text]
        if isinstance(value, Exception):
            raise value
        return value

    def parse_stage2(self, text: str) -> Stage2Result:
        self.calls.append((TranslationStage.STAGE_2, text))
        if self.on_parse is not None:
            self.on_parse()
        value = self.stage2[text]
        if isinstance(value, Exception):
            raise value
        return value


class FakeRepairFactory:
    def __init__(self, on_build: Callable[[], None] | None = None) -> None:
        self.calls: list[tuple[str, tuple[str, ...]]] = []
        self.on_build = on_build

    def build(
        self,
        original: ChatCompletionRequest,
        *,
        invalid_output: str,
        validation_errors: tuple[str, ...],
    ) -> ChatCompletionRequest:
        self.calls.append((invalid_output, validation_errors))
        if self.on_build is not None:
            self.on_build()
        return replace(original, repair_attempt=1)


class FakePreviewSink:
    def __init__(self) -> None:
        self.updates: list[tuple[str, int]] = []
        self.clears: list[TranslationCorrelation] = []

    def update(
        self,
        correlation: TranslationCorrelation,
        text: str,
        *,
        repair_attempt: int,
    ) -> None:
        del correlation
        self.updates.append((text, repair_attempt))

    def clear(self, correlation: TranslationCorrelation) -> None:
        self.clears.append(correlation)


class FakeCommitSink:
    def __init__(self) -> None:
        self.commits: list[tuple[TranslationCorrelation, object]] = []

    def commit(self, correlation: TranslationCorrelation, result: object) -> None:
        self.commits.append((correlation, result))


class FakeGuard:
    def __init__(self) -> None:
        self.lock = RLock()
        self.cancelled = False
        self.stage1_current = True
        self.stage2_valid = True
        self.overlay_current = True

    def is_cancelled(self, correlation: TranslationCorrelation) -> bool:
        del correlation
        with self.lock:
            return self.cancelled

    def is_stage1_current(self, correlation: TranslationCorrelation) -> bool:
        del correlation
        with self.lock:
            return self.stage1_current

    def is_stage2_correlation_valid(
        self,
        correlation: TranslationCorrelation,
    ) -> bool:
        del correlation
        with self.lock:
            return self.stage2_valid

    def is_overlay_current(self, correlation: TranslationCorrelation) -> bool:
        del correlation
        with self.lock:
            return self.overlay_current

    def commit_if_current(
        self,
        correlation: TranslationCorrelation,
        commit: Callable[[bool], TranslationCommitOutcome],
    ) -> GuardedCommitOutcome:
        with self.lock:
            if self.cancelled:
                return GuardedCommitOutcome.CANCELLED
            if (
                correlation.stage is TranslationStage.STAGE_1
                and not self.stage1_current
            ):
                return GuardedCommitOutcome.STALE
            if (
                correlation.stage is TranslationStage.STAGE_2
                and not self.stage2_valid
            ):
                return GuardedCommitOutcome.STALE
            allow_overlay = (
                correlation.stage is TranslationStage.STAGE_1 or self.overlay_current
            )
            outcome = commit(allow_overlay)
            return {
                TranslationCommitOutcome.COMMITTED: GuardedCommitOutcome.COMMITTED,
                TranslationCommitOutcome.DATABASE_ONLY: (
                    GuardedCommitOutcome.DATABASE_ONLY
                ),
                TranslationCommitOutcome.FAILED: GuardedCommitOutcome.COMMIT_FAILED,
            }[outcome]

    def cancel(self) -> None:
        with self.lock:
            self.cancelled = True


def _use_case(
    provider: FakeProvider,
    codec: FakeCodec,
    *,
    repair: FakeRepairFactory | None = None,
    preview: FakePreviewSink | None = None,
    commit: object | None = None,
    overlay: FakeCommitSink | None = None,
    database: FakeCommitSink | None = None,
    guard: FakeGuard | None = None,
) -> TranslateStructured:
    return TranslateStructured(
        provider,
        codec,
        repair or FakeRepairFactory(),
        preview_sink=preview,
        commit_sink=commit,  # type: ignore[arg-type]
        overlay_sink=overlay,
        database_sink=database,
        guard=guard,
    )


def test_stage1_stream_updates_temporary_preview_then_commits_valid_result() -> None:
    correlation = _correlation()
    provider = FakeProvider([["va", "lid"]])
    codec = FakeCodec(stage1={"valid": _stage1()})
    preview, overlay, database = FakePreviewSink(), FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        provider,
        codec,
        preview=preview,
        overlay=overlay,
        database=database,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.COMMITTED
    assert result.attempts == 1
    assert result.preview_update_count == 2
    assert preview.updates == [("va", 0), ("valid", 0)]
    assert preview.clears == [correlation]
    assert [entry[1] for entry in overlay.commits] == [_stage1()]
    assert [entry[1] for entry in database.commits] == [_stage1()]
    assert codec.stage1_region_ids == [("dialogue",)]


def test_stage1_passes_app_region_ids_to_codec_in_correlation_order() -> None:
    correlation = TranslationCorrelation(
        "request-multi",
        "capture-multi",
        "session-multi",
        TranslationStage.STAGE_1,
        (
            RegionSentenceCorrelation("choice-secondary", "sentence-choice"),
            RegionSentenceCorrelation("dialogue-primary", "sentence-dialogue"),
        ),
    )
    context = Stage1ValidationContext(
        correlation,
        (
            Stage1RegionInput("dialogue-primary", "The gate is closed."),
            Stage1RegionInput("choice-secondary", "Wait here."),
        ),
    )
    stage1 = Stage1Result(
        (
            Stage1RegionResult("choice-secondary", "여기서 기다려.", ()),
            Stage1RegionResult("dialogue-primary", "문이 닫혔어.", ()),
        )
    )
    codec = FakeCodec(stage1={"valid": stage1})

    result = _use_case(FakeProvider([["valid"]]), codec).execute(
        _request(correlation),
        context,
    )

    assert result.status is TranslationExecutionStatus.COMMITTED
    assert codec.stage1_region_ids == [
        ("choice-secondary", "dialogue-primary")
    ]


def test_invalid_first_response_is_cleared_and_repaired_exactly_once() -> None:
    correlation = _correlation()
    provider = FakeProvider([["bad"], ["valid"]])
    codec = FakeCodec(
        stage1={
            "bad": StructuredOutputError("schema mismatch"),
            "valid": _stage1(),
        }
    )
    repair = FakeRepairFactory()
    preview, overlay, database = FakePreviewSink(), FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        provider,
        codec,
        repair=repair,
        preview=preview,
        overlay=overlay,
        database=database,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.COMMITTED
    assert result.attempts == 2
    assert [request.repair_attempt for request in provider.requests] == [0, 1]
    assert all(request.generation_options is None for request in provider.requests)
    assert repair.calls == [("bad", ("schema mismatch",))]
    assert preview.updates == [("bad", 0), ("valid", 1)]
    assert len(overlay.commits) == len(database.commits) == 1


def test_repair_cannot_change_generation_options() -> None:
    correlation = _correlation()
    provider = FakeProvider([["bad"], ["must-not-run"]])

    class OptionChangingRepairFactory(FakeRepairFactory):
        def build(
            self,
            original: ChatCompletionRequest,
            *,
            invalid_output: str,
            validation_errors: tuple[str, ...],
        ) -> ChatCompletionRequest:
            repair = super().build(
                original,
                invalid_output=invalid_output,
                validation_errors=validation_errors,
            )
            return replace(
                repair,
                generation_options=ChatGenerationOptions(
                    temperature=0.7,
                    max_new_tokens=64,
                ),
            )

    result = _use_case(
        provider,
        FakeCodec(stage1={"bad": StructuredOutputError("invalid")}),
        repair=OptionChangingRepairFactory(),
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.PROVIDER_ERROR
    assert result.error == "repair request failed: ValueError"
    assert len(provider.requests) == 1
    assert provider.requests[0].generation_options is None


def test_business_validation_failure_also_uses_single_repair() -> None:
    correlation = _correlation()
    wrong = Stage1Result((Stage1RegionResult("other", "오류 번역", ()),))
    provider = FakeProvider([["wrong"], ["valid"]])
    codec = FakeCodec(stage1={"wrong": wrong, "valid": _stage1()})
    repair = FakeRepairFactory()

    result = _use_case(provider, codec, repair=repair).execute(
        _request(correlation),
        _stage1_context(correlation),
    )

    assert result.status is TranslationExecutionStatus.COMMITTED
    assert "requested region IDs" in repair.calls[0][1][0]


def test_two_invalid_responses_never_reach_overlay_or_database() -> None:
    correlation = _correlation()
    provider = FakeProvider([["bad-one"], ["bad-two"]])
    codec = FakeCodec(
        stage1={
            "bad-one": StructuredOutputError("first invalid"),
            "bad-two": StructuredOutputError("second invalid"),
        }
    )
    preview, overlay, database = FakePreviewSink(), FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        provider,
        codec,
        preview=preview,
        overlay=overlay,
        database=database,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.INVALID
    assert result.attempts == 2
    assert overlay.commits == database.commits == []
    assert len(preview.clears) == 2


def test_cancelled_request_is_discarded_before_provider_or_preview() -> None:
    correlation = _correlation()
    provider = FakeProvider([["valid"]])
    guard = FakeGuard()
    guard.cancelled = True
    preview, overlay, database = FakePreviewSink(), FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        provider,
        FakeCodec(stage1={"valid": _stage1()}),
        preview=preview,
        overlay=overlay,
        database=database,
        guard=guard,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.CANCELLED
    assert result.attempts == 0
    assert provider.requests == []
    assert preview.updates == []
    assert overlay.commits == database.commits == []


def test_stale_stage1_chunk_is_not_assembled_and_prior_preview_is_cleared() -> None:
    correlation = _correlation()
    guard = FakeGuard()

    class StalingProvider(FakeProvider):
        def stream(self, request, *, is_cancelled):
            self.requests.append(request)

            def generate():
                yield TextDelta(request.correlation, "first")
                guard.stage1_current = False
                assert is_cancelled() is True
                yield TextDelta(request.correlation, "discarded")

            return generate()

    provider = StalingProvider([])
    codec = FakeCodec(stage1={})
    preview, overlay, database = FakePreviewSink(), FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        provider,
        codec,
        preview=preview,
        overlay=overlay,
        database=database,
        guard=guard,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.STALE
    assert result.preview_update_count == 1
    assert preview.updates == [("first", 0)]
    assert codec.calls == []
    assert overlay.commits == database.commits == []


def test_cancellation_after_complete_bytes_but_before_commit_discards_result() -> None:
    correlation = _correlation()
    guard = FakeGuard()
    codec = FakeCodec(stage1={"valid": _stage1()})
    codec.on_parse = lambda: setattr(guard, "cancelled", True)
    overlay, database = FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        FakeProvider([["valid"]]),
        codec,
        overlay=overlay,
        database=database,
        guard=guard,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.CANCELLED
    assert overlay.commits == database.commits == []


def test_cancellation_during_repair_build_prevents_second_provider_call() -> None:
    correlation = _correlation()
    guard = FakeGuard()
    provider = FakeProvider([["bad"], ["must-not-run"]])
    repair = FakeRepairFactory(lambda: setattr(guard, "cancelled", True))

    result = _use_case(
        provider,
        FakeCodec(stage1={"bad": StructuredOutputError("invalid")}),
        repair=repair,
        guard=guard,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.CANCELLED
    assert len(provider.requests) == 1


def test_mismatched_stream_correlation_fails_closed_without_repair() -> None:
    correlation = _correlation()
    other = _correlation(request_id="other")

    class WrongProvider(FakeProvider):
        def stream(self, request, *, is_cancelled):
            del is_cancelled
            self.requests.append(request)
            return iter((TextDelta(other, "foreign"),))

    repair = FakeRepairFactory()
    overlay, database = FakeCommitSink(), FakeCommitSink()
    result = _use_case(
        WrongProvider([]),
        FakeCodec(),
        repair=repair,
        overlay=overlay,
        database=database,
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.CORRELATION_ERROR
    assert repair.calls == []
    assert overlay.commits == database.commits == []


def test_provider_error_does_not_expose_exception_message_or_secret() -> None:
    correlation = _correlation()
    result = _use_case(
        FakeProvider([RuntimeError("prompt=private api_key=secret")]),
        FakeCodec(),
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.PROVIDER_ERROR
    assert result.error == "provider stream failed: RuntimeError"
    assert "private" not in result.error
    assert "secret" not in result.error


def test_late_valid_stage2_commits_database_only() -> None:
    correlation = _correlation(TranslationStage.STAGE_2)
    guard = FakeGuard()
    guard.overlay_current = False
    overlay, database = FakeCommitSink(), FakeCommitSink()

    result = _use_case(
        FakeProvider([["detail"]]),
        FakeCodec(stage2={"detail": _stage2()}),
        overlay=overlay,
        database=database,
        guard=guard,
    ).execute(_request(correlation), _stage2_context(correlation))

    assert result.status is TranslationExecutionStatus.DATABASE_ONLY
    assert overlay.commits == []
    assert [commit[1] for commit in database.commits] == [_stage2()]


def test_current_stage2_commits_overlay_and_database() -> None:
    correlation = _correlation(TranslationStage.STAGE_2)
    overlay, database = FakeCommitSink(), FakeCommitSink()
    result = _use_case(
        FakeProvider([["detail"]]),
        FakeCodec(stage2={"detail": _stage2()}),
        overlay=overlay,
        database=database,
    ).execute(_request(correlation), _stage2_context(correlation))

    assert result.status is TranslationExecutionStatus.COMMITTED
    assert len(overlay.commits) == len(database.commits) == 1


def test_invalid_original_stage2_correlation_is_discarded_before_stream() -> None:
    correlation = _correlation(TranslationStage.STAGE_2)
    guard = FakeGuard()
    guard.stage2_valid = False
    provider = FakeProvider([["detail"]])
    overlay, database = FakeCommitSink(), FakeCommitSink()
    result = _use_case(
        provider,
        FakeCodec(stage2={"detail": _stage2()}),
        overlay=overlay,
        database=database,
        guard=guard,
    ).execute(_request(correlation), _stage2_context(correlation))

    assert result.status is TranslationExecutionStatus.STALE
    assert provider.requests == []
    assert overlay.commits == database.commits == []


def test_request_and_validation_context_correlation_must_match() -> None:
    with pytest.raises(ValueError, match="correlations must match"):
        _use_case(FakeProvider([]), FakeCodec()).execute(
            _request(_correlation()),
            _stage1_context(_correlation(request_id="other")),
        )


def test_guard_transition_and_commit_share_one_atomic_boundary() -> None:
    correlation = _correlation()
    guard = FakeGuard()
    commit_started = Event()
    release_commit = Event()

    class BlockingDatabaseSink(FakeCommitSink):
        def commit(self, correlation, result):
            commit_started.set()
            assert release_commit.wait(timeout=1)
            super().commit(correlation, result)

    database = BlockingDatabaseSink()
    overlay = FakeCommitSink()
    commit_sink = OrderedTranslationCommitSink(database, overlay)
    results = []
    use_case = _use_case(
        FakeProvider([["valid"]]),
        FakeCodec(stage1={"valid": _stage1()}),
        commit=commit_sink,
        guard=guard,
    )
    worker = Thread(
        target=lambda: results.append(
            use_case.execute(_request(correlation), _stage1_context(correlation))
        )
    )
    worker.start()
    assert commit_started.wait(timeout=1)

    transition_started = Event()
    transition = Thread(
        target=lambda: (transition_started.set(), guard.cancel()),
    )
    transition.start()
    assert transition_started.wait(timeout=1)
    transition.join(timeout=0.05)
    assert transition.is_alive()

    release_commit.set()
    worker.join(timeout=1)
    transition.join(timeout=1)

    assert results[0].status is TranslationExecutionStatus.COMMITTED
    assert len(database.commits) == len(overlay.commits) == 1
    assert guard.cancelled is True


def test_database_failure_is_fail_closed_and_never_calls_overlay() -> None:
    correlation = _correlation()

    class FailingDatabaseSink(FakeCommitSink):
        def commit(self, correlation, result):
            super().commit(correlation, result)
            raise RuntimeError("database-secret-detail")

    database = FailingDatabaseSink()
    overlay = FakeCommitSink()
    result = _use_case(
        FakeProvider([["valid"]]),
        FakeCodec(stage1={"valid": _stage1()}),
        commit=OrderedTranslationCommitSink(database, overlay),
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.COMMIT_FAILED
    assert result.error == "translation commit failed"
    assert "secret" not in result.error
    assert len(database.commits) == 1
    assert overlay.commits == []


def test_overlay_failure_keeps_durable_database_as_database_only() -> None:
    correlation = _correlation()

    class FailingOverlaySink(FakeCommitSink):
        def commit(self, correlation, result):
            raise RuntimeError("overlay-secret-detail")

    database = FakeCommitSink()
    overlay = FailingOverlaySink()
    result = _use_case(
        FakeProvider([["valid"]]),
        FakeCodec(stage1={"valid": _stage1()}),
        commit=OrderedTranslationCommitSink(database, overlay),
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.DATABASE_ONLY
    assert result.result == _stage1()
    assert len(database.commits) == 1


def test_custom_commit_coordinator_exception_is_sanitized() -> None:
    correlation = _correlation()

    class RaisingCommitCoordinator:
        def commit(self, correlation, result, *, overlay_allowed):
            del correlation, result, overlay_allowed
            raise RuntimeError("coordinator-secret-detail")

    result = _use_case(
        FakeProvider([["valid"]]),
        FakeCodec(stage1={"valid": _stage1()}),
        commit=RaisingCommitCoordinator(),
    ).execute(_request(correlation), _stage1_context(correlation))

    assert result.status is TranslationExecutionStatus.COMMIT_FAILED
    assert result.error == "translation commit boundary failed"
    assert "secret" not in result.error
