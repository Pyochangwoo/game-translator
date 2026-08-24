from __future__ import annotations

from collections.abc import Callable, Iterator

import pytest

from game_translator.application.auto_translation import DetectedRegionText
from game_translator.application.ports.text_source import TextSourceReadResult
from game_translator.application.ports.translation import ChatCompletionRequest
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.translation_cache import (
    FastCacheScope,
    TranslationCacheService,
)
from game_translator.application.use_cases.capture_game_region import CaptureGameRegion
from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.application.use_cases.translate_default_region import (
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationRequest,
    DefaultRegionTranslationStatus,
    TranslateDefaultRegion,
)
from game_translator.application.use_cases.translate_plain import TranslatePlain
from game_translator.domain.glossary import (
    GLOSSARY_NORMALIZATION_VERSION,
    GlossaryEntry,
    GlossaryEntryType,
    GlossarySnapshot,
)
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
    OcrModelVariant,
    OcrPixelFormat,
    OcrPreprocessOptions,
    OcrProviderResult,
    OcrRecognitionOptions,
    PreparedOcrImage,
)
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TextDelta,
    TranslationCorrelation,
    TranslationStage,
)


def _window(*, minimized: bool = False) -> GameWindow:
    return GameWindow(
        window_id=100,
        process_id=200,
        process_name="game.exe",
        window_class="GameWindow",
        title="Game",
        client_x=10,
        client_y=20,
        client_width=2,
        client_height=2,
        minimized=minimized,
    )


def _correlation(
    *,
    request_id: str = "request-1",
    stage: TranslationStage = TranslationStage.STAGE_1,
    regions: tuple[RegionSentenceCorrelation, ...] | None = None,
) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id=request_id,
        capture_group_id="capture-1",
        session_id="session-1",
        stage=stage,
        regions=regions
        or (RegionSentenceCorrelation("default-region", "sentence-1"),),
    )


def _frame(*, black: bool = False) -> CapturedFrame:
    pixel = bytes((0, 0, 0, 255)) if black else bytes((255, 255, 255, 255))
    return CapturedFrame(
        width=2,
        height=2,
        stride=8,
        data=pixel * 4,
        capture_ms=2,
    )


def _prepared() -> PreparedOcrImage:
    return PreparedOcrImage(
        width=4,
        height=4,
        stride=4,
        data=bytes(16),
        pixel_format=OcrPixelFormat.GRAY8,
        preprocess_ms=3,
    )


def _line(text: str, confidence: float = 0.9) -> OcrLine:
    return OcrLine(text, confidence, OcrBounds(0, 0, 20, 10))


class FakeCaptureProvider:
    def __init__(
        self,
        frame: CapturedFrame,
        *,
        error: Exception | None = None,
    ) -> None:
        self.frame = frame
        self.error = error
        self.calls: list[GameWindow] = []

    def capture_client(self, window: GameWindow) -> CapturedFrame:
        self.calls.append(window)
        if self.error is not None:
            raise self.error
        return self.frame


class FakePreprocessor:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[CapturedFrame, OcrPreprocessOptions]] = []

    def preprocess(
        self,
        frame: CapturedFrame,
        options: OcrPreprocessOptions,
    ) -> PreparedOcrImage:
        self.calls.append((frame, options))
        if self.error is not None:
            raise self.error
        return _prepared()


class FakeOcrProvider:
    def __init__(self, result: OcrProviderResult) -> None:
        self.result = result
        self.calls: list[tuple[PreparedOcrImage, OcrModelVariant]] = []

    def recognize(
        self,
        image: PreparedOcrImage,
        model: OcrModelVariant,
    ) -> OcrProviderResult:
        self.calls.append((image, model))
        return self.result


class FakeChatProvider:
    def __init__(
        self,
        chunks: tuple[str, ...] = ("마라는 ", "기다린다."),
        *,
        correlation: TranslationCorrelation | None = None,
    ) -> None:
        self.chunks = chunks
        self.correlation = correlation
        self.requests: list[ChatCompletionRequest] = []
        self.closed = False

    def stream(
        self,
        request: ChatCompletionRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> Iterator[TextDelta]:
        del is_cancelled
        self.requests.append(request)
        try:
            for chunk in self.chunks:
                yield TextDelta(self.correlation or request.correlation, chunk)
        finally:
            self.closed = True


class FakePreviewSink:
    def __init__(self) -> None:
        self.updates: list[DefaultRegionTranslationPreview] = []
        self.clears: list[TranslationCorrelation] = []

    def update(self, preview: DefaultRegionTranslationPreview) -> None:
        self.updates.append(preview)

    def clear(self, correlation: TranslationCorrelation) -> None:
        self.clears.append(correlation)


class FakeTextSourceProvider:
    def __init__(
        self,
        *,
        text: str = "Mara waits.",
        error: Exception | None = None,
    ) -> None:
        self.text = text
        self.error = error
        self.calls = 0

    def read(self, endpoint, binding, *, is_cancelled):
        del endpoint, binding, is_cancelled
        self.calls += 1
        if self.error is not None:
            raise self.error
        return TextSourceReadResult(self.text, 6.5)

    def close(self) -> None:
        return None


class FakeCacheBackend:
    def __init__(self) -> None:
        self.rows = {}

    def lookup_cache(self, cache_kind, cache_key):
        return self.rows.get((cache_kind, cache_key))

    def store_cache(self, write) -> bool:
        self.rows[(write.cache_kind, write.cache_key)] = write.result_json
        return True

    def lookup_detail_cache(self, descriptor):
        del descriptor
        return None

    def store_detail_cache(self, descriptor, result_json) -> bool:
        del descriptor, result_json
        return True


def _runner(
    *,
    frame: CapturedFrame | None = None,
    capture_error: Exception | None = None,
    preprocess_error: Exception | None = None,
    ocr_result: OcrProviderResult | None = None,
    chat: FakeChatProvider | None = None,
) -> tuple[
    TranslateDefaultRegion,
    FakeCaptureProvider,
    FakePreprocessor,
    FakeOcrProvider,
    FakeChatProvider,
]:
    capture = FakeCaptureProvider(
        frame or _frame(),
        error=capture_error,
    )
    preprocessor = FakePreprocessor(error=preprocess_error)
    ocr = FakeOcrProvider(
        ocr_result
        or OcrProviderResult((_line("Mara waits."),), ocr_ms=4, model_load_ms=5)
    )
    chat = chat or FakeChatProvider()
    runner = TranslateDefaultRegion(
        CaptureGameRegion(capture),
        RecognizeText(preprocessor, ocr),
        TranslatePlain(chat),
    )
    return runner, capture, preprocessor, ocr, chat


def _request(
    *,
    window: GameWindow | None = None,
    correlation: TranslationCorrelation | None = None,
    glossary: GlossarySnapshot | None = None,
) -> DefaultRegionTranslationRequest:
    return DefaultRegionTranslationRequest(
        window=window or _window(),
        region=NormalizedRect(0, 0, 1, 1),
        correlation=correlation or _correlation(),
        ocr_options=OcrRecognitionOptions(
            model=OcrModelVariant.TINY,
            confidence_threshold=0.5,
        ),
        glossary_snapshot=glossary,
    )


def _glossary() -> GlossarySnapshot:
    return GlossarySnapshot(
        glossary_id="glossary-1",
        profile_id="profile-1",
        version=2,
        normalization_version=GLOSSARY_NORMALIZATION_VERSION,
        entries=(
            GlossaryEntry(
                entry_id="entry-mara",
                source="Mara",
                target="마라",
                entry_type=GlossaryEntryType.CHARACTER,
            ),
        ),
    )


def test_pipeline_runs_each_stage_and_emits_only_correlated_cumulative_preview() -> None:
    runner, capture, preprocessor, ocr, chat = _runner()
    preview = FakePreviewSink()
    request = _request(glossary=_glossary())

    result = runner.execute(
        request,
        is_cancelled=lambda: False,
        is_current=lambda correlation: correlation is request.correlation,
        preview_sink=preview,
    )

    assert result.status is DefaultRegionTranslationStatus.SUCCEEDED
    assert result.correlation is request.correlation
    assert result.source_text == "Mara waits."
    assert result.translation == "마라는 기다린다."
    assert result.mean_confidence == pytest.approx(0.9)
    assert result.glossary_selection is not None
    assert [entry.source for entry in result.glossary_selection.entries] == ["Mara"]
    assert len(capture.calls) == len(preprocessor.calls) == len(ocr.calls) == 1
    assert len(chat.requests) == 1
    assert chat.requests[0].messages[-1].content == "Mara waits."
    assert "- Mara -> 마라" in chat.requests[0].messages[0].content
    assert [update.translation for update in preview.updates] == [
        "마라는 ",
        "마라는 기다린다.",
    ]
    assert all(update.source_text == "Mara waits." for update in preview.updates)
    assert all(update.correlation is request.correlation for update in preview.updates)
    assert preview.clears == []

    timings = result.timings
    assert timings.capture_ms == 2
    assert timings.crop_ms >= 0
    assert timings.preprocess_ms == 3
    assert timings.ocr_ms == 4
    assert timings.model_load_ms == 5
    assert timings.glossary_ms >= 0
    assert timings.stage1_first_token_ms is not None
    assert timings.stage1_first_preview_ms is not None
    assert timings.stage1_first_preview_ms >= timings.stage1_first_token_ms
    assert timings.stage1_ai_ms >= timings.stage1_first_preview_ms
    assert timings.validation_ms >= 0
    assert timings.total_stage1_ms >= 0


def test_fast_cache_hit_skips_provider_and_emits_final_preview() -> None:
    capture = FakeCaptureProvider(_frame())
    preprocessor = FakePreprocessor()
    ocr = FakeOcrProvider(
        OcrProviderResult((_line("Mara waits."),), ocr_ms=4, model_load_ms=5)
    )
    chat = FakeChatProvider()
    cache = TranslationCacheService(FakeCacheBackend())
    scope = FastCacheScope(
        "profile-1",
        RegionType.DIALOGUE,
        "OPENAI_COMPATIBLE_EXTERNAL",
        "rosetta",
    )
    assert cache.store_fast(
        scope,
        "Mara waits.",
        "마라는 기다린다.",
        context_selection=None,
        glossary_selection=None,
    )
    snapshot = SourceVisualSnapshot(
        background=_frame(),
        pixel_rect=PixelRect(0, 0, 2, 2),
        content_bounds=OcrBounds(0, 0, 2, 2),
        cleanup_ms=0.25,
    )

    class Cleaner:
        def clean(self, _frame_value, _pixel_rect, _lines, *, coordinate_scale):
            assert coordinate_scale == 2.0
            return snapshot

    runner = TranslateDefaultRegion(
        CaptureGameRegion(capture),
        RecognizeText(preprocessor, ocr),
        TranslatePlain(chat),
        text_replacement_cleaner=Cleaner(),
        translation_cache=cache,
        cache_scope_resolver=lambda _region_id: scope,
    )
    preview = FakePreviewSink()

    result = runner.execute(
        _request(),
        is_cancelled=lambda: False,
        is_current=lambda _correlation: True,
        preview_sink=preview,
    )

    assert result.status is DefaultRegionTranslationStatus.SUCCEEDED
    assert result.translation == "마라는 기다린다."
    assert result.cache_hit
    assert result.visual_snapshot is snapshot
    assert chat.requests == []
    assert [update.translation for update in preview.updates] == ["마라는 기다린다."]


def test_cancelled_before_capture_clears_preview_and_short_circuits() -> None:
    runner, capture, preprocessor, ocr, chat = _runner()
    preview = FakePreviewSink()

    result = runner.execute(
        _request(),
        is_cancelled=lambda: True,
        is_current=lambda correlation: True,
        preview_sink=preview,
    )

    assert result.status is DefaultRegionTranslationStatus.CANCELLED
    assert result.source_text is result.translation is None
    assert capture.calls == preprocessor.calls == ocr.calls == chat.requests == []
    assert preview.updates == []
    assert len(preview.clears) == 1


def test_minimized_and_capture_error_are_distinct_and_do_not_run_ocr() -> None:
    minimized_runner, minimized_capture, preprocessor, ocr, chat = _runner()
    minimized = minimized_runner.execute(
        _request(window=_window(minimized=True)),
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
    )

    assert minimized.status is DefaultRegionTranslationStatus.WINDOW_MINIMIZED
    assert minimized.error_type == "WindowMinimizedError"
    assert minimized_capture.calls == preprocessor.calls == ocr.calls == chat.requests == []

    failed_runner, capture, preprocessor, ocr, chat = _runner(
        capture_error=RuntimeError("private capture detail")
    )
    failed = failed_runner.execute(
        _request(),
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
    )

    assert failed.status is DefaultRegionTranslationStatus.CAPTURE_ERROR
    assert failed.error_type == "RuntimeError"
    assert failed.source_text is failed.translation is None
    assert len(capture.calls) == 1
    assert preprocessor.calls == ocr.calls == chat.requests == []


def test_black_frame_stops_before_ocr_and_translation() -> None:
    runner, capture, preprocessor, ocr, chat = _runner(frame=_frame(black=True))

    result = runner.execute(
        _request(),
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
    )

    assert result.status is DefaultRegionTranslationStatus.BLACK_FRAME
    assert len(capture.calls) == 1
    assert preprocessor.calls == ocr.calls == chat.requests == []


@pytest.mark.parametrize(
    ("ocr_result", "expected"),
    [
        (
            OcrProviderResult((), ocr_ms=4),
            DefaultRegionTranslationStatus.OCR_EMPTY,
        ),
        (
            OcrProviderResult((_line("faint", 0.49),), ocr_ms=4),
            DefaultRegionTranslationStatus.OCR_LOW_CONFIDENCE,
        ),
    ],
)
def test_non_ok_ocr_status_never_calls_translation(
    ocr_result: OcrProviderResult,
    expected: DefaultRegionTranslationStatus,
) -> None:
    runner, capture, preprocessor, ocr, chat = _runner(ocr_result=ocr_result)

    result = runner.execute(
        _request(),
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
    )

    assert result.status is expected
    assert len(capture.calls) == len(preprocessor.calls) == len(ocr.calls) == 1
    assert chat.requests == []
    assert result.source_text is result.translation is None


def test_ocr_exception_is_sanitized_and_stops_before_translation() -> None:
    runner, capture, preprocessor, ocr, chat = _runner(
        preprocess_error=RuntimeError("ocr source text secret")
    )

    result = runner.execute(
        _request(),
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
    )

    assert result.status is DefaultRegionTranslationStatus.OCR_ERROR
    assert result.error_type == "RuntimeError"
    assert result.source_text is result.translation is None
    assert len(capture.calls) == len(preprocessor.calls) == 1
    assert ocr.calls == chat.requests == []


def test_invalid_final_translation_clears_preview_and_does_not_expose_text() -> None:
    runner, _, _, _, chat = _runner(
        chat=FakeChatProvider(("English only.",))
    )
    preview = FakePreviewSink()
    request = _request()

    result = runner.execute(
        request,
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
        preview_sink=preview,
    )

    assert result.status is DefaultRegionTranslationStatus.TRANSLATION_INVALID
    assert result.error_type == "PlainTranslationValidationError"
    assert result.source_text is result.translation is None
    assert [update.translation for update in preview.updates] == ["English only."]
    assert preview.clears == [request.correlation]
    assert chat.closed is True


def test_wrong_stream_correlation_never_reaches_preview() -> None:
    request = _request()
    other = _correlation(request_id="other-request")
    runner, _, _, _, _ = _runner(
        chat=FakeChatProvider(correlation=other)
    )
    preview = FakePreviewSink()

    result = runner.execute(
        request,
        is_cancelled=lambda: False,
        is_current=lambda correlation: True,
        preview_sink=preview,
    )

    assert result.status is DefaultRegionTranslationStatus.CORRELATION_ERROR
    assert result.error_type == "StreamCorrelationError"
    assert result.source_text is result.translation is None
    assert preview.updates == []
    assert preview.clears == [request.correlation]


def test_stale_mid_stream_discards_later_chunk_and_clears_prior_preview() -> None:
    current = {"value": True}

    class StalingChatProvider(FakeChatProvider):
        def stream(
            self,
            request: ChatCompletionRequest,
            *,
            is_cancelled: Callable[[], bool],
        ) -> Iterator[TextDelta]:
            self.requests.append(request)
            try:
                yield TextDelta(request.correlation, "마라는 ")
                current["value"] = False
                assert is_cancelled() is True
                yield TextDelta(request.correlation, "폐기된다.")
            finally:
                self.closed = True

    runner, _, _, _, chat = _runner(
        chat=StalingChatProvider()
    )
    preview = FakePreviewSink()
    request = _request()

    result = runner.execute(
        request,
        is_cancelled=lambda: False,
        is_current=lambda correlation: current["value"],
        preview_sink=preview,
    )

    assert result.status is DefaultRegionTranslationStatus.STALE
    assert result.source_text is result.translation is None
    assert [update.translation for update in preview.updates] == ["마라는 "]
    assert preview.clears == [request.correlation]
    assert chat.closed is True


def test_request_requires_one_stage1_region_and_explicit_normalized_rect() -> None:
    with pytest.raises(ValueError, match="STAGE_1"):
        _request(correlation=_correlation(stage=TranslationStage.STAGE_2))

    multi = _correlation(
        regions=(
            RegionSentenceCorrelation("default", "sentence-1"),
            RegionSentenceCorrelation("choice", "sentence-2"),
        )
    )
    with pytest.raises(ValueError, match="one correlated region"):
        _request(correlation=multi)

    with pytest.raises(TypeError, match="NormalizedRect"):
        DefaultRegionTranslationRequest(
            window=_window(),
            region=None,  # type: ignore[arg-type]
            correlation=_correlation(),
        )


def test_melonds_text_bypasses_capture_and_lazy_ocr_before_translation() -> None:
    capture = FakeCaptureProvider(_frame())
    text_source = FakeTextSourceProvider()
    chat = FakeChatProvider()
    ocr_factory_calls: list[int] = []

    def unavailable_ocr() -> RecognizeText:
        ocr_factory_calls.append(1)
        raise AssertionError("direct melonDS text must not initialize OCR")

    runner = TranslateDefaultRegion(
        CaptureGameRegion(capture),
        unavailable_ocr,
        TranslatePlain(chat),
        text_source_provider=text_source,
    )
    request = DefaultRegionTranslationRequest(
        window=_window(),
        region=NormalizedRect(0, 0, 1, 1),
        correlation=_correlation(),
        text_source=RegionTextSource(
            kind=TextSourceKind.MELONDS_GDB,
            melon_ds=MelonDsMemoryBinding(
                cpu=MelonDsCpu.ARM9,
                address=0x02000100,
                max_bytes=64,
            ),
        ),
        melon_ds_endpoint=MelonDsEndpoint(expected_game_identity="ADAE"),
    )

    result = runner.execute(
        request,
        is_cancelled=lambda: False,
        is_current=lambda correlation: correlation is request.correlation,
    )

    assert result.status is DefaultRegionTranslationStatus.SUCCEEDED
    assert result.source_text == "Mara waits."
    assert result.resolved_text_source is TextSourceKind.MELONDS_GDB
    assert result.text_source_fallback_used is False
    assert result.timings.text_source_ms == pytest.approx(6.5)
    assert result.timings.capture_ms == result.timings.ocr_ms == 0
    assert capture.calls == []
    assert ocr_factory_calls == []
    assert text_source.calls == 1
    assert chat.requests[0].messages[-1].content == "Mara waits."


def test_preacquired_auto_text_bypasses_capture_ocr_and_direct_provider() -> None:
    capture = FakeCaptureProvider(_frame())
    text_source = FakeTextSourceProvider()
    chat = FakeChatProvider()
    visual_snapshot = SourceVisualSnapshot(
        background=_frame(),
        pixel_rect=PixelRect(0, 0, 2, 2),
        content_bounds=OcrBounds(0, 0, 2, 2),
        cleanup_ms=1,
    )

    def unavailable_ocr() -> RecognizeText:
        raise AssertionError("pre-acquired automatic text must not initialize OCR")

    runner = TranslateDefaultRegion(
        CaptureGameRegion(capture),
        unavailable_ocr,
        TranslatePlain(chat),
        text_source_provider=text_source,
    )
    request = DefaultRegionTranslationRequest(
        window=_window(),
        region=NormalizedRect(0, 0, 1, 1),
        correlation=_correlation(),
        detected_text=DetectedRegionText(
            text="Mara waits.",
            resolved_text_source=TextSourceKind.SCREEN_OCR,
            mean_confidence=0.93,
            capture_ms=3.5,
            ocr_ms=7.5,
            visual_snapshot=visual_snapshot,
        ),
    )

    result = runner.execute(
        request,
        is_cancelled=lambda: False,
        is_current=lambda correlation: correlation is request.correlation,
    )

    assert result.status is DefaultRegionTranslationStatus.SUCCEEDED
    assert result.source_text == "Mara waits."
    assert result.mean_confidence == pytest.approx(0.93)
    assert result.timings.capture_ms == pytest.approx(3.5)
    assert result.timings.ocr_ms == pytest.approx(7.5)
    assert result.visual_snapshot is visual_snapshot
    assert capture.calls == []
    assert text_source.calls == 0
