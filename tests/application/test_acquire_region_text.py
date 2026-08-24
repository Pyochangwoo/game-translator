from __future__ import annotations

from collections.abc import Callable

from game_translator.application.ports.text_source import TextSourceReadResult
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.use_cases.acquire_region_text import (
    AcquireRegionText,
    AcquireRegionTextRequest,
    AcquireRegionTextStatus,
)
from game_translator.application.use_cases.capture_game_region import CaptureGameRegion
from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.domain.models import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelRect,
)
from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrModelVariant,
    OcrPixelFormat,
    OcrPreprocessOptions,
    OcrProviderResult,
    PreparedOcrImage,
)
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)


def _window() -> GameWindow:
    return GameWindow(
        window_id=100,
        process_id=200,
        process_name="melonDS.exe",
        window_class="melonDS",
        title="melonDS",
        client_x=0,
        client_y=0,
        client_width=2,
        client_height=2,
        minimized=False,
    )


def _frame() -> CapturedFrame:
    return CapturedFrame(
        width=2,
        height=2,
        stride=8,
        data=bytes((255, 255, 255, 255)) * 4,
        capture_ms=2,
    )


class _TextSource:
    def __init__(
        self,
        result: TextSourceReadResult | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.result = result or TextSourceReadResult("Engine text", 3)
        self.error = error
        self.calls = 0

    def read(
        self,
        endpoint: MelonDsEndpoint,
        binding: MelonDsMemoryBinding,
        *,
        is_cancelled: Callable[[], bool],
    ) -> TextSourceReadResult:
        del endpoint, binding, is_cancelled
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result

    def close(self) -> None:
        return None


class _Capture:
    def __init__(self) -> None:
        self.calls = 0

    def capture_client(self, window: GameWindow) -> CapturedFrame:
        del window
        self.calls += 1
        return _frame()


class _Preprocessor:
    def __init__(self) -> None:
        self.calls = 0

    def preprocess(
        self,
        frame: CapturedFrame,
        options: OcrPreprocessOptions,
    ) -> PreparedOcrImage:
        del frame, options
        self.calls += 1
        return PreparedOcrImage(
            width=2,
            height=2,
            stride=2,
            data=bytes(4),
            pixel_format=OcrPixelFormat.GRAY8,
            preprocess_ms=3,
        )


class _Ocr:
    def __init__(self) -> None:
        self.calls = 0

    def recognize(
        self,
        image: PreparedOcrImage,
        model: OcrModelVariant,
    ) -> OcrProviderResult:
        del image, model
        self.calls += 1
        return OcrProviderResult(
            (OcrLine("OCR text", 0.9, OcrBounds(0, 0, 10, 10)),),
            ocr_ms=4,
            model_load_ms=5,
        )


class _Cleaner:
    def __init__(self, snapshot: SourceVisualSnapshot) -> None:
        self.snapshot = snapshot
        self.calls = []

    def clean(self, frame, pixel_rect, lines, *, coordinate_scale):
        self.calls.append((frame, pixel_rect, lines, coordinate_scale))
        return self.snapshot


def _source(*, fallback: bool = True) -> RegionTextSource:
    return RegionTextSource(
        kind=TextSourceKind.MELONDS_GDB,
        melon_ds=MelonDsMemoryBinding(
            cpu=MelonDsCpu.ARM9,
            address=0x02000100,
            max_bytes=32,
        ),
        fallback_to_ocr=fallback,
    )


def _request(source: RegionTextSource) -> AcquireRegionTextRequest:
    return AcquireRegionTextRequest(
        window=_window(),
        region=NormalizedRect(0, 0, 1, 1),
        text_source=source,
        melon_ds_endpoint=MelonDsEndpoint(),
    )


def _runner(
    source: _TextSource,
) -> tuple[AcquireRegionText, _Capture, _Preprocessor, _Ocr, list[int]]:
    capture = _Capture()
    preprocessor = _Preprocessor()
    ocr = _Ocr()
    factory_calls: list[int] = []

    def make_recognizer() -> RecognizeText:
        factory_calls.append(1)
        return RecognizeText(preprocessor, ocr)

    runner = AcquireRegionText(
        source,
        CaptureGameRegion(capture),
        make_recognizer,
    )
    return runner, capture, preprocessor, ocr, factory_calls


def test_melon_ds_success_never_initializes_or_calls_ocr() -> None:
    source = _TextSource(TextSourceReadResult("Mara waits.", 7))
    runner, capture, preprocessor, ocr, factory_calls = _runner(source)

    result = runner.execute(_request(_source()), is_cancelled=lambda: False)

    assert result.status is AcquireRegionTextStatus.SUCCEEDED
    assert result.resolved_kind is TextSourceKind.MELONDS_GDB
    assert result.text == "Mara waits."
    assert result.timings.melon_ds_ms == 7
    assert result.timings.capture_ms == result.timings.ocr_ms == 0
    assert source.calls == 1
    assert capture.calls == preprocessor.calls == ocr.calls == 0
    assert factory_calls == []


def test_melon_ds_error_falls_back_to_lazy_ocr_once() -> None:
    source = _TextSource(error=RuntimeError("private guest bytes"))
    runner, capture, preprocessor, ocr, factory_calls = _runner(source)

    result = runner.execute(_request(_source()), is_cancelled=lambda: False)

    assert result.status is AcquireRegionTextStatus.SUCCEEDED
    assert result.resolved_kind is TextSourceKind.SCREEN_OCR
    assert result.text == "OCR text"
    assert result.fallback_used is True
    assert capture.calls == preprocessor.calls == ocr.calls == 1
    assert factory_calls == [1]


def test_empty_engine_text_without_fallback_fails_before_capture() -> None:
    source = _TextSource(TextSourceReadResult("", 1))
    runner, capture, preprocessor, ocr, factory_calls = _runner(source)

    result = runner.execute(
        _request(_source(fallback=False)),
        is_cancelled=lambda: False,
    )

    assert result.status is AcquireRegionTextStatus.MELONDS_EMPTY
    assert result.text is result.resolved_kind is None
    assert capture.calls == preprocessor.calls == ocr.calls == 0
    assert factory_calls == []


def test_cancellation_after_engine_failure_prevents_ocr_fallback() -> None:
    source = _TextSource(error=RuntimeError("private guest bytes"))
    runner, capture, preprocessor, ocr, factory_calls = _runner(source)
    answers = iter((False, True))

    result = runner.execute(
        _request(_source()),
        is_cancelled=lambda: next(answers),
    )

    assert result.status is AcquireRegionTextStatus.CANCELLED
    assert result.text is None
    assert capture.calls == preprocessor.calls == ocr.calls == 0
    assert factory_calls == []


def test_successful_ocr_exposes_worker_generated_visual_snapshot() -> None:
    source = _TextSource(error=RuntimeError("private guest bytes"))
    capture = _Capture()
    preprocessor = _Preprocessor()
    ocr = _Ocr()
    snapshot = SourceVisualSnapshot(
        background=_frame(),
        pixel_rect=PixelRect(0, 0, 2, 2),
        content_bounds=OcrBounds(0, 0, 2, 2),
        cleanup_ms=0.5,
    )
    cleaner = _Cleaner(snapshot)
    runner = AcquireRegionText(
        source,
        CaptureGameRegion(capture),
        RecognizeText(preprocessor, ocr),
        text_replacement_cleaner=cleaner,
    )

    result = runner.execute(_request(_source()), is_cancelled=lambda: False)

    assert result.status is AcquireRegionTextStatus.SUCCEEDED
    assert result.visual_snapshot is snapshot
    assert len(cleaner.calls) == 1
    frame, pixel_rect, lines, coordinate_scale = cleaner.calls[0]
    assert frame == _frame()
    assert pixel_rect == PixelRect(0, 0, 2, 2)
    assert lines == (OcrLine("OCR text", 0.9, OcrBounds(0, 0, 10, 10)),)
    assert coordinate_scale == 2.0
