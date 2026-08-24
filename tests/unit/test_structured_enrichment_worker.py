from __future__ import annotations

from threading import Event, get_ident

from game_translator.application.ports.translation import (
    ChatCompletionRequest,
    ChatMessage,
    ChatRole,
)
from game_translator.application.progressive_enrichment import (
    EnrichmentRunStatus,
    ProgressiveEnrichmentScheduler,
    StructuredEnrichmentWork,
)
from game_translator.application.translation_validation import (
    Stage1RegionInput,
    Stage1ValidationContext,
)
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
)
from game_translator.application.use_cases.translate_structured import (
    TranslationExecutionResult,
    TranslationExecutionStatus,
)
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import OcrRegion
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.infrastructure.ai.structured_enrichment_worker import (
    StructuredEnrichmentWorker,
    TransportCompatibleStructuredExecutor,
)

REGION_ID = "11111111-1111-4111-8111-111111111111"


def _correlation(
    *,
    item_ids: tuple[str, ...] = (),
    capture_group_id: str = "capture-group",
    session_id: str = "session",
    sentence_id: str = "sentence",
) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id=f"structured-{capture_group_id}",
        capture_group_id=capture_group_id,
        session_id=session_id,
        stage=TranslationStage.STAGE_1,
        regions=(
            RegionSentenceCorrelation(
                REGION_ID,
                sentence_id,
                item_ids,
            ),
        ),
    )


def _region() -> OcrRegion:
    return OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 1),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _fast_result(
    *,
    capture_group_id: str = "capture-group",
    sentence_id: str = "sentence",
) -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=_correlation(
            capture_group_id=capture_group_id,
            sentence_id=sentence_id,
        ),
        source_text="Take the lantern.",
        translation="등불을 가져가.",
        mean_confidence=0.99,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=0.1,
            stage1_ai_ms=0.2,
            total_stage1_ms=0.3,
        ),
    )


class _WorkFactory:
    def build_stage1(self, region, fast_result) -> StructuredEnrichmentWork:
        fast_correlation = fast_result.correlation
        fast_region = fast_correlation.regions[0]
        correlation = _correlation(
            item_ids=("item-1",),
            capture_group_id=fast_correlation.capture_group_id,
            session_id=fast_correlation.session_id,
            sentence_id=fast_region.sentence_id,
        )
        return StructuredEnrichmentWork(
            ChatCompletionRequest(
                correlation,
                (
                    ChatMessage(ChatRole.SYSTEM, "Extract learning items."),
                    ChatMessage(ChatRole.USER, fast_result.source_text or "missing"),
                ),
                json_schema={
                    "type": "object",
                    "properties": {
                        "translation": {"type": "string", "maxLength": 2000}
                    },
                },
            ),
            Stage1ValidationContext(
                correlation,
                (Stage1RegionInput(region.id, fast_result.source_text or "missing"),),
            ),
        )

    def build_stage2(self, stage1_work, stage1_result) -> StructuredEnrichmentWork:
        del stage1_work, stage1_result
        raise AssertionError("invalid Stage 1 output must not create Stage 2 work")


class _InvalidExecutor:
    def __init__(
        self,
        *,
        executed: Event,
        factory_threads: list[int],
        execute_threads: list[int],
        close_threads: list[int],
        release: Event | None = None,
    ) -> None:
        self._executed = executed
        self._execute_threads = execute_threads
        self._close_threads = close_threads
        self._release = release
        factory_threads.append(get_ident())

    def execute(self, request, context) -> TranslationExecutionResult:
        del request, context
        self._execute_threads.append(get_ident())
        self._executed.set()
        if self._release is not None:
            assert self._release.wait(2.0)
        return TranslationExecutionResult(
            TranslationExecutionStatus.INVALID,
            None,
            1,
            0,
        )

    def close(self) -> None:
        self._close_threads.append(get_ident())


def test_transport_wrapper_changes_only_the_request_copy_and_closes_once() -> None:
    observed: list[ChatCompletionRequest] = []
    closed: list[None] = []

    class Delegate:
        def execute(self, request, context) -> TranslationExecutionResult:
            del context
            observed.append(request)
            return TranslationExecutionResult(
                TranslationExecutionStatus.INVALID,
                None,
                1,
                0,
            )

    correlation = _correlation(item_ids=("item-1",))
    context = Stage1ValidationContext(
        correlation,
        (Stage1RegionInput(REGION_ID, "Take the lantern."),),
    )
    request = ChatCompletionRequest(
        correlation,
        (ChatMessage(ChatRole.USER, "Take the lantern."),),
        json_schema={
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 200}},
        },
    )
    executor = TransportCompatibleStructuredExecutor(
        Delegate(),
        close=lambda: closed.append(None),
    )

    executor.execute(request, context)
    executor.close()
    executor.close()

    assert observed[0] is not request
    assert "maxLength" in request.json_schema["properties"]["text"]
    assert "maxLength" not in observed[0].json_schema["properties"]["text"]
    assert closed == [None]


def test_transport_wrapper_cooperatively_cancels_at_the_total_stage_deadline() -> None:
    cancelled = Event()
    observed: list[TranslationCorrelation] = []

    class Delegate:
        def execute(self, request, context) -> TranslationExecutionResult:
            del request, context
            assert cancelled.wait(1.0)
            return TranslationExecutionResult(
                TranslationExecutionStatus.CANCELLED,
                None,
                1,
                0,
            )

    correlation = _correlation(item_ids=("item-1",))
    context = Stage1ValidationContext(
        correlation,
        (Stage1RegionInput(REGION_ID, "Take the lantern."),),
    )
    request = ChatCompletionRequest(
        correlation,
        (ChatMessage(ChatRole.USER, "Take the lantern."),),
    )

    def cancel(active: TranslationCorrelation) -> None:
        observed.append(active)
        cancelled.set()

    executor = TransportCompatibleStructuredExecutor(
        Delegate(),
        cancel=cancel,
        stage_timeout_seconds=0.01,
    )

    result = executor.execute(request, context)

    assert result.status is TranslationExecutionStatus.CANCELLED
    assert observed == [correlation]


def test_worker_creates_executes_and_closes_provider_off_the_caller_thread() -> None:
    caller_thread = get_ident()
    executed = Event()
    factory_threads: list[int] = []
    execute_threads: list[int] = []
    close_threads: list[int] = []
    results = []
    result_ready = Event()

    def receive_result(result) -> None:
        results.append(result)
        result_ready.set()

    scheduler = ProgressiveEnrichmentScheduler(_WorkFactory())
    worker = StructuredEnrichmentWorker(
        scheduler,
        lambda _is_cancelled: _InvalidExecutor(
            executed=executed,
            factory_threads=factory_threads,
            execute_threads=execute_threads,
            close_threads=close_threads,
        ),
        on_result=receive_result,
    )

    worker.start()
    worker.begin_group("capture-group", "session")
    worker.enqueue(_region(), _fast_result())
    assert executed.wait(0.05) is False
    assert worker.seal_group("capture-group") is True

    assert executed.wait(2.0)
    assert result_ready.wait(2.0)
    assert worker.close() is True
    assert worker.is_alive is False
    assert execute_threads
    assert all(thread_id != caller_thread for thread_id in factory_threads)
    assert all(thread_id != caller_thread for thread_id in execute_threads)
    assert all(thread_id != caller_thread for thread_id in close_threads)
    assert any(result.status is EnrichmentRunStatus.INVALID for result in results)


def test_bounded_close_reports_a_live_cooperative_provider_without_claiming_kill() -> None:
    executed = Event()
    release = Event()
    factory_threads: list[int] = []
    execute_threads: list[int] = []
    close_threads: list[int] = []
    scheduler = ProgressiveEnrichmentScheduler(_WorkFactory())
    worker = StructuredEnrichmentWorker(
        scheduler,
        lambda _is_cancelled: _InvalidExecutor(
            executed=executed,
            factory_threads=factory_threads,
            execute_threads=execute_threads,
            close_threads=close_threads,
            release=release,
        ),
        join_timeout_seconds=0.01,
    )

    worker.start()
    worker.begin_group("capture-group", "session")
    worker.enqueue(_region(), _fast_result())
    assert executed.wait(0.05) is False
    assert worker.seal_group("capture-group") is True
    assert executed.wait(2.0)

    assert worker.close() is False
    assert worker.is_alive is True

    release.set()
    assert worker.close() is True
    assert worker.is_alive is False
    assert execute_threads
    assert set(close_threads) == set(execute_threads)


def test_worker_close_cancels_an_executor_factory_still_starting() -> None:
    factory_started = Event()
    cancellation_observed = Event()
    results = []

    def create_executor(is_cancelled):
        factory_started.set()
        while not is_cancelled():
            cancellation_observed.wait(0.005)
        cancellation_observed.set()
        raise RuntimeError("cancelled startup")

    scheduler = ProgressiveEnrichmentScheduler(_WorkFactory())
    worker = StructuredEnrichmentWorker(
        scheduler,
        create_executor,
        on_result=results.append,
    )
    worker.start()
    worker.begin_group("capture-group", "session")
    worker.enqueue(_region(), _fast_result())
    assert worker.seal_group("capture-group") is True
    assert factory_started.wait(2.0)

    assert worker.close() is True
    assert cancellation_observed.is_set()
    assert worker.is_alive is False
    assert results == []


def test_group_change_cancels_an_executor_factory_for_the_stale_group() -> None:
    factory_started = Event()
    cancellation_observed = Event()
    results = []

    def create_executor(is_cancelled):
        factory_started.set()
        while not is_cancelled():
            cancellation_observed.wait(0.005)
        cancellation_observed.set()
        raise RuntimeError("stale startup")

    scheduler = ProgressiveEnrichmentScheduler(_WorkFactory())
    worker = StructuredEnrichmentWorker(
        scheduler,
        create_executor,
        on_result=results.append,
    )
    worker.start()
    worker.begin_group("old-group", "session")
    worker.enqueue(
        _region(),
        _fast_result(
            capture_group_id="old-group",
            sentence_id="old-sentence",
        ),
    )
    assert worker.seal_group("old-group") is True
    assert factory_started.wait(2.0)

    worker.begin_group("new-group", "session")

    assert cancellation_observed.wait(2.0)
    assert worker.close() is True
    assert results == []


def test_group_change_closes_old_executor_and_waits_for_new_fast_seal() -> None:
    old_started = Event()
    release_old = Event()
    new_executed = Event()
    executions: list[tuple[int, str]] = []
    closed: list[int] = []
    next_executor_id = iter((1, 2, 3))

    class GroupExecutor:
        def __init__(self, executor_id: int) -> None:
            self.executor_id = executor_id

        def execute(self, request, context) -> TranslationExecutionResult:
            del context
            group_id = request.correlation.capture_group_id
            executions.append((self.executor_id, group_id))
            if group_id == "old-group":
                old_started.set()
                assert release_old.wait(2.0)
            else:
                new_executed.set()
            return TranslationExecutionResult(
                TranslationExecutionStatus.INVALID,
                None,
                1,
                0,
            )

        def close(self) -> None:
            closed.append(self.executor_id)

    scheduler = ProgressiveEnrichmentScheduler(_WorkFactory())
    worker = StructuredEnrichmentWorker(
        scheduler,
        lambda _is_cancelled: GroupExecutor(next(next_executor_id)),
    )
    worker.start()
    worker.begin_group("old-group", "session")
    worker.enqueue(
        _region(),
        _fast_result(
            capture_group_id="old-group",
            sentence_id="old-sentence",
        ),
    )
    worker.seal_group("old-group")
    assert old_started.wait(2.0)

    worker.begin_group("new-group", "session")
    worker.enqueue(
        _region(),
        _fast_result(
            capture_group_id="new-group",
            sentence_id="new-sentence",
        ),
    )
    release_old.set()
    assert new_executed.wait(0.05) is False

    worker.seal_group("new-group")
    assert new_executed.wait(2.0)
    assert worker.close() is True

    old_executor_ids = {
        executor_id for executor_id, group_id in executions if group_id == "old-group"
    }
    new_executor_ids = {
        executor_id for executor_id, group_id in executions if group_id == "new-group"
    }
    assert old_executor_ids
    assert new_executor_ids
    assert old_executor_ids.isdisjoint(new_executor_ids)
    assert old_executor_ids.issubset(set(closed))
    assert new_executor_ids.issubset(set(closed))
