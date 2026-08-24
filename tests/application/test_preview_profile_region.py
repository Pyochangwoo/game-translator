from __future__ import annotations

from game_translator.application.ports.text_source import TextSourceReadResult
from game_translator.application.use_cases import (
    AcquireRegionTextStatus,
    CaptureResult,
    PreviewProfileRegion,
    RecognizeTextResult,
)
from game_translator.domain import (
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    OcrModelVariant,
    OcrRecognitionOptions,
    OcrRegion,
    OcrStatus,
    PixelRect,
    RegionType,
)
from game_translator.domain.text_source import (
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    RegionTextSource,
    TextSourceKind,
)

REGION_ID = "33333333-3333-4333-8333-333333333333"


class FakeCapture:
    def __init__(self, result: CaptureResult) -> None:
        self.result = result
        self.calls: list[tuple[GameWindow, NormalizedRect]] = []

    def execute(self, window: GameWindow, rect: NormalizedRect) -> CaptureResult:
        self.calls.append((window, rect))
        return self.result


class FakeRecognize:
    def __init__(self, result: RecognizeTextResult) -> None:
        self.result = result
        self.calls: list[tuple[CapturedFrame, OcrRecognitionOptions]] = []

    def execute(
        self,
        frame: CapturedFrame,
        options: OcrRecognitionOptions,
    ) -> RecognizeTextResult:
        self.calls.append((frame, options))
        return self.result


class FakeTextSource:
    def __init__(self) -> None:
        self.calls = 0

    def read(self, endpoint, binding, *, is_cancelled):
        del endpoint, binding, is_cancelled
        self.calls += 1
        return TextSourceReadResult("Engine dialogue", 4.0)

    def close(self) -> None:
        return None


def _window() -> GameWindow:
    return GameWindow(1, 2, "Game.exe", "Class", "Game", 0, 0, 2, 2, False)


def _region() -> OcrRegion:
    return OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0.5, 1, 0.5),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(model=OcrModelVariant.TINY),
        context_enabled=True,
    )


def _capture(*, black: bool) -> CaptureResult:
    frame = CapturedFrame(2, 1, 8, bytes([255] * 8), 1)
    return CaptureResult(frame, PixelRect(0, 1, 2, 1), black, 1, 0.1)


def _recognition() -> RecognizeTextResult:
    return RecognizeTextResult(
        status=OcrStatus.OK,
        text="Hello",
        lines=(),
        detected_lines=(),
        mean_confidence=0.9,
        confidence_threshold=0.5,
        model=OcrModelVariant.TINY,
        preprocess_ms=1,
        ocr_ms=2,
        model_load_ms=0,
        pipeline_ms=3,
    )


def test_region_preview_uses_saved_roi_and_ocr_options() -> None:
    capture = FakeCapture(_capture(black=False))
    recognize = FakeRecognize(_recognition())
    region = _region()

    result = PreviewProfileRegion(capture, recognize).execute(_window(), region)  # type: ignore[arg-type]

    assert result.region_id == REGION_ID
    assert result.recognition is recognize.result
    assert capture.calls == [(_window(), region.rect)]
    assert recognize.calls == [(capture.result.frame, region.ocr_options)]


def test_black_capture_does_not_waste_an_ocr_call() -> None:
    capture = FakeCapture(_capture(black=True))
    recognize = FakeRecognize(_recognition())

    result = PreviewProfileRegion(capture, recognize).execute(_window(), _region())  # type: ignore[arg-type]

    assert result.capture.black_frame is True
    assert result.recognition is None
    assert recognize.calls == []


def test_melonds_preview_bypasses_capture_and_lazy_ocr() -> None:
    capture = FakeCapture(_capture(black=False))
    provider = FakeTextSource()
    ocr_factory_calls: list[int] = []

    def make_ocr():
        ocr_factory_calls.append(1)
        return FakeRecognize(_recognition())

    region = _region()
    region = OcrRegion(
        id=region.id,
        name=region.name,
        region_type=region.region_type,
        rect=region.rect,
        enabled=region.enabled,
        is_additional_target=region.is_additional_target,
        ocr_options=region.ocr_options,
        context_enabled=region.context_enabled,
        text_source=RegionTextSource(
            kind=TextSourceKind.MELONDS_GDB,
            melon_ds=MelonDsMemoryBinding(
                cpu=MelonDsCpu.ARM9,
                address=0x02000100,
                max_bytes=64,
            ),
        ),
    )
    result = PreviewProfileRegion(
        capture,  # type: ignore[arg-type]
        make_ocr,
        text_source_provider=provider,
        melon_ds_endpoint=MelonDsEndpoint(expected_game_identity="ADAE"),
    ).execute(_window(), region)

    assert result.capture is result.recognition is None
    assert result.acquisition is not None
    assert result.acquisition.status is AcquireRegionTextStatus.SUCCEEDED
    assert result.acquisition.text == "Engine dialogue"
    assert provider.calls == 1
    assert capture.calls == []
    assert ocr_factory_calls == []
