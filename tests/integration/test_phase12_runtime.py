from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from game_translator.application.auto_translation import DetectedRegionText
from game_translator.application.ports.text_source import TextSourceReadResult
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.use_cases import (
    CaptureGameRegion,
    ProfileTranslationScope,
    ProfileTranslationStatus,
    RecognizeText,
)
from game_translator.bootstrap import application as application_module
from game_translator.domain.context import ContextSelection, ContextSettings
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelRect,
    RegionType,
)
from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrPixelFormat,
    OcrProviderResult,
    OcrRecognitionOptions,
    PreparedOcrImage,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.translation import TextDelta
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.config import AiProviderMode, AiSettings

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEFAULT_ID = "22222222-2222-4222-8222-222222222222"
CHOICE_ID = "33333333-3333-4333-8333-333333333333"


def _window() -> GameWindow:
    return GameWindow(
        window_id=1201,
        process_id=1202,
        process_name="Game.exe",
        window_class="Game Window",
        title="Phase 12 Game",
        client_x=100,
        client_y=200,
        client_width=8,
        client_height=8,
        minimized=False,
        dpi=144,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    default = OcrRegion(
        id=DEFAULT_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0, 1, 1),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    choice = OcrRegion(
        id=CHOICE_ID,
        name="Choice",
        region_type=RegionType.CHOICE,
        rect=NormalizedRect(0, 0, 1, 1),
        enabled=True,
        is_additional_target=True,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id="44444444-4444-4444-8444-444444444444",
        game_name="Game",
        name="Phase 12 Profile",
        matcher=WindowMatcher("Game.exe", "Game Window", "Phase 12 Game"),
        default_region_id=DEFAULT_ID,
        regions=(default, choice),
        created_at=now,
        updated_at=now,
    )


class _CaptureProvider:
    def capture_client(self, _window: GameWindow) -> CapturedFrame:
        return CapturedFrame(
            width=8,
            height=8,
            stride=32,
            data=b"\x10\x20\x30\xff" * 64,
            capture_ms=1,
        )


class _Preprocessor:
    def preprocess(self, frame, _options) -> PreparedOcrImage:
        return PreparedOcrImage(
            width=frame.width,
            height=frame.height,
            stride=frame.width,
            data=b"\x80" * (frame.width * frame.height),
            pixel_format=OcrPixelFormat.GRAY8,
            preprocess_ms=1,
        )


class _OcrProvider:
    def __init__(self) -> None:
        self._sources = iter(("The gate is open.", "Enter now."))

    def recognize(self, _image, _model) -> OcrProviderResult:
        return OcrProviderResult(
            lines=(
                OcrLine(
                    next(self._sources),
                    0.99,
                    OcrBounds(0, 0, 20, 10),
                ),
            ),
            ocr_ms=1,
        )


class _ContextRepository:
    def load(self, profile_id: str) -> ContextSettings:
        assert profile_id == PROFILE_ID
        return ContextSettings(
            previous_sentence_count=1,
            include_previous_translation=True,
        )

    def save(self, _profile_id: str, settings: ContextSettings) -> ContextSettings:
        return settings

    def delete(self, _profile_id: str) -> None:
        return None


class _EnrichmentQueue:
    def __init__(self) -> None:
        self.groups = []
        self.enqueued: list[tuple[str, ContextSelection | None]] = []
        self.sealed = []
        self.aborted = []

    def begin_group(self, capture_group_id: str, session_id: str) -> None:
        self.groups.append((capture_group_id, session_id))

    def enqueue(self, region, _result, context_selection=None) -> None:
        self.enqueued.append((region.id, context_selection))

    def seal_group(self, capture_group_id: str) -> bool:
        self.sealed.append(capture_group_id)
        return True

    def abort_group(self, capture_group_id: str) -> bool:
        self.aborted.append(capture_group_id)
        return True


class _Progress:
    def __init__(self) -> None:
        self.started_group = None
        self.committed = []
        self.committed_results = []

    def started(self, capture_group_id: str) -> None:
        self.started_group = capture_group_id

    def preview(self, _region, _preview) -> None:
        return None

    def clear(self, _correlation) -> None:
        return None

    def commit(self, region, result) -> None:
        self.committed.append((region.id, result.correlation))
        self.committed_results.append(result)

    def failed(self, _region, _status) -> None:
        raise AssertionError("both focused Regions must succeed")


def test_profile_runtime_reuses_one_fast_client_and_retains_exact_context_lineage(
    monkeypatch,
) -> None:
    clients = []

    class StreamClient:
        def __init__(self, **_options) -> None:
            self.requests = []
            self._translations = iter(("문이 열려 있다.", "지금 들어가라."))
            clients.append(self)

        def stream(self, request, *, is_cancelled):
            assert not is_cancelled()
            self.requests.append(request)
            yield TextDelta(request.correlation, next(self._translations))

        def close(self) -> None:
            return None

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
            self.close()

    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        StreamClient,
    )
    profile = _profile()
    context = application_module._RuntimeDialogueContext(
        _ContextRepository(),
        "session-1",
        report_error=lambda _message, _error: None,
    )
    context.activate(profile)
    queue = _EnrichmentQueue()
    progress = _Progress()
    runtime = application_module._ProfileTranslationRuntime(
        lambda: AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase12-test",
        ),
        CaptureGameRegion(_CaptureProvider()),
        lambda: RecognizeText(_Preprocessor(), _OcrProvider()),
        context,
        queue,
    )

    result = runtime.execute(
        _window(),
        profile,
        ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        None,
        lambda: False,
        lambda _capture_group_id: True,
        progress,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert len(clients) == 1
    assert [
        request.correlation.regions[0].region_id
        for request in clients[0].requests
    ] == [DEFAULT_ID, CHOICE_ID]
    assert len({request.correlation.capture_group_id for request in clients[0].requests}) == 1
    assert progress.started_group == result.capture_group_id
    assert [region_id for region_id, _correlation in progress.committed] == [
        DEFAULT_ID,
        CHOICE_ID,
    ]
    assert queue.groups == [(result.capture_group_id, "session-1")]
    assert queue.sealed == [result.capture_group_id]
    default_selection = queue.enqueued[0][1]
    assert queue.enqueued[0][0] == DEFAULT_ID
    assert default_selection is not None
    assert default_selection.entries == ()
    choice_selection = queue.enqueued[1][1]
    assert choice_selection is not None
    assert choice_selection.entries[0].source_text == "The gate is open."
    assert choice_selection.entries[0].translation == "문이 열려 있다."

    assert runtime.cancel_active() is True
    assert queue.aborted == [result.capture_group_id]


def test_profile_runtime_strips_visual_snapshot_only_at_fast_persistence_boundary(
    monkeypatch,
) -> None:
    class StreamClient:
        def __init__(self, **_options) -> None:
            return None

        def stream(self, request, *, is_cancelled):
            assert not is_cancelled()
            yield TextDelta(request.correlation, "문이 열려 있다.")

        def close(self) -> None:
            return None

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
            self.close()

    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        StreamClient,
    )
    profile = _profile()
    context = application_module._RuntimeDialogueContext(
        _ContextRepository(),
        "session-1",
        report_error=lambda _message, _error: None,
    )
    context.activate(profile)
    persisted = []
    progress = _Progress()
    runtime = application_module._ProfileTranslationRuntime(
        lambda: AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase12-test",
        ),
        CaptureGameRegion(_CaptureProvider()),
        lambda: RecognizeText(_Preprocessor(), _OcrProvider()),
        context,
        _EnrichmentQueue(),
        fast_persistence_sink=lambda record: (
            persisted.append(record) or application_module.FastPersistenceOutcome.ADDED
        ),
    )
    visual_snapshot = SourceVisualSnapshot(
        background=CapturedFrame(
            width=8,
            height=8,
            stride=32,
            data=b"\x10\x20\x30\xff" * 64,
            capture_ms=1,
        ),
        pixel_rect=PixelRect(0, 0, 8, 8),
        content_bounds=OcrBounds(0, 0, 8, 8),
        cleanup_ms=0.5,
    )

    result = runtime.execute_detected(
        _window(),
        profile,
        DetectedRegionText(
            "The gate is open.",
            TextSourceKind.SCREEN_OCR,
            visual_snapshot=visual_snapshot,
        ),
        lambda: False,
        lambda _capture_group_id: True,
        progress,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert len(persisted) == 1
    assert persisted[0].result.visual_snapshot is None
    assert progress.committed_results[0].visual_snapshot is visual_snapshot


def test_profile_runtime_reuses_one_melonds_reader_and_never_initializes_ocr(
    monkeypatch,
) -> None:
    stream_clients = []

    class StreamClient:
        def __init__(self, **_options) -> None:
            self.requests = []
            self._translations = iter(("문이 열려 있다.", "지금 들어가라."))
            stream_clients.append(self)

        def stream(self, request, *, is_cancelled):
            assert not is_cancelled()
            self.requests.append(request)
            yield TextDelta(request.correlation, next(self._translations))

        def close(self) -> None:
            return None

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
            return None

    memory_readers = []

    class MemoryReader:
        def __init__(self) -> None:
            self.sources = iter(
                (
                    "The gate is open.",
                    "Enter now.",
                    "The gate is open.",
                    "Enter now.",
                )
            )
            self.calls = []
            self.closed = False
            self.cancel_calls = 0
            memory_readers.append(self)

        def read(self, endpoint, binding, *, is_cancelled):
            assert not is_cancelled()
            self.calls.append((endpoint, binding))
            return TextSourceReadResult(next(self.sources), 2.0)

        def close(self) -> None:
            self.closed = True

        def cancel_active(self) -> bool:
            self.cancel_calls += 1
            return False

    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        StreamClient,
    )
    base = _profile()
    direct_regions = tuple(
        replace(
            region,
            text_source=RegionTextSource(
                kind=TextSourceKind.MELONDS_GDB,
                melon_ds=MelonDsMemoryBinding(
                    cpu=MelonDsCpu.ARM9,
                    address=0x02000100 + index * 0x100,
                    max_bytes=64,
                ),
            ),
        )
        for index, region in enumerate(base.regions)
    )
    profile = replace(
        base,
        regions=direct_regions,
        melon_ds_endpoint=MelonDsEndpoint(expected_game_identity="ADAE"),
    )
    context = application_module._RuntimeDialogueContext(
        _ContextRepository(),
        "session-1",
        report_error=lambda _message, _error: None,
    )
    context.activate(profile)
    queue = _EnrichmentQueue()
    progress = _Progress()
    capture_calls: list[int] = []

    class CaptureMustNotRun:
        def capture_client(self, _window):
            capture_calls.append(1)
            raise AssertionError("direct melonDS text must bypass capture")

    ocr_factory_calls: list[int] = []

    def ocr_must_not_initialize():
        ocr_factory_calls.append(1)
        raise AssertionError("direct melonDS text must bypass OCR")

    memory_reader = MemoryReader()
    runtime = application_module._ProfileTranslationRuntime(
        lambda: AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase12a-test",
        ),
        CaptureGameRegion(CaptureMustNotRun()),
        ocr_must_not_initialize,
        context,
        queue,
        text_source_provider=memory_reader,
    )

    result = runtime.execute(
        _window(),
        profile,
        ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        None,
        lambda: False,
        lambda _capture_group_id: True,
        progress,
    )
    second_result = runtime.execute(
        _window(),
        profile,
        ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        None,
        lambda: False,
        lambda _capture_group_id: True,
        progress,
    )

    assert result.status is ProfileTranslationStatus.SUCCEEDED
    assert second_result.status is ProfileTranslationStatus.SUCCEEDED
    assert len(memory_readers) == 1
    assert len(memory_readers[0].calls) == 4
    assert memory_readers[0].closed is False
    assert runtime.cancel_active() is True
    assert memory_reader.cancel_calls == 1
    memory_reader.close()
    assert memory_readers[0].closed is True
    assert capture_calls == ocr_factory_calls == []
    assert len(stream_clients) == 2
    assert [
        request.messages[-1].content
        for client in stream_clients
        for request in client.requests
    ] == ["The gate is open.", "Enter now."] * 2
