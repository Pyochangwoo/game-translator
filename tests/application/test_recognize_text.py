from __future__ import annotations

from collections.abc import Iterator

import pytest

from game_translator.application.ocr_text import normalize_ocr_lines, sort_ocr_lines
from game_translator.application.ports.ocr import OcrPreprocessor, OcrProvider
from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.domain.models import CapturedFrame
from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrModelVariant,
    OcrPixelFormat,
    OcrPreprocessOptions,
    OcrProviderResult,
    OcrRecognitionOptions,
    OcrStatus,
    PreparedOcrImage,
)


def _frame() -> CapturedFrame:
    return CapturedFrame(
        width=2,
        height=2,
        stride=8,
        data=bytes(16),
        capture_ms=1,
    )


def _prepared() -> PreparedOcrImage:
    return PreparedOcrImage(
        width=4,
        height=4,
        stride=4,
        data=bytes(16),
        pixel_format=OcrPixelFormat.GRAY8,
        preprocess_ms=1.5,
    )


def _line(
    text: str,
    confidence: float,
    left: float,
    top: float,
    right: float,
    bottom: float,
) -> OcrLine:
    return OcrLine(text, confidence, OcrBounds(left, top, right, bottom))


class FakePreprocessor:
    def __init__(self, image: PreparedOcrImage) -> None:
        self.image = image
        self.calls: list[tuple[CapturedFrame, OcrPreprocessOptions]] = []

    def preprocess(
        self,
        frame: CapturedFrame,
        options: OcrPreprocessOptions,
    ) -> PreparedOcrImage:
        self.calls.append((frame, options))
        return self.image


class FakeProvider:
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


def _clock(*values: int) -> Iterator[int]:
    yield from values


def test_ocr_ports_are_satisfied_structurally() -> None:
    preprocessor: OcrPreprocessor = FakePreprocessor(_prepared())
    provider: OcrProvider = FakeProvider(OcrProviderResult((), 0))

    image = preprocessor.preprocess(_frame(), OcrPreprocessOptions())
    assert provider.recognize(image, OcrModelVariant.SMALL).lines == ()


def test_recognize_text_filters_sorts_and_normalizes_with_separate_timings() -> None:
    detected = (
        _line("world !", 0.8, 60, 11, 120, 31),
        _line(" ignored ", 0.49, 0, 50, 50, 70),
        _line(" Hello  ", 0.95, 0, 10, 50, 30),
        _line("\uff21", 0.75, 0, 40, 20, 60),
    )
    preprocessor = FakePreprocessor(_prepared())
    provider = FakeProvider(OcrProviderResult(detected, ocr_ms=4.0, model_load_ms=9.0))
    ticks = _clock(1_000_000, 8_000_000)
    settings = OcrRecognitionOptions(
        model=OcrModelVariant.TINY,
        confidence_threshold=0.5,
        preprocess=OcrPreprocessOptions(scale=3, threshold=100),
    )

    result = RecognizeText(
        preprocessor,
        provider,
        perf_counter_ns=lambda: next(ticks),
    ).execute(_frame(), settings)

    assert result.status is OcrStatus.OK
    assert result.text == "Hello world! A"
    assert [line.text.strip() for line in result.lines] == ["Hello", "world !", "\uff21"]
    assert [line.text.strip() for line in result.detected_lines] == [
        "Hello",
        "world !",
        "\uff21",
        "ignored",
    ]
    assert result.mean_confidence == pytest.approx((0.95 + 0.8 + 0.75) / 3)
    assert (result.preprocess_ms, result.ocr_ms, result.model_load_ms) == (1.5, 4.0, 9.0)
    assert (result.preprocess_ocr_ms, result.pipeline_ms) == (5.5, 7.0)
    assert preprocessor.calls[0][1] is settings.preprocess
    assert provider.calls == [(_prepared(), OcrModelVariant.TINY)]


def test_empty_and_low_confidence_results_are_distinct() -> None:
    empty = RecognizeText(
        FakePreprocessor(_prepared()),
        FakeProvider(OcrProviderResult((), ocr_ms=1)),
        perf_counter_ns=iter((0, 1_000_000)).__next__,
    ).execute(_frame())
    low = RecognizeText(
        FakePreprocessor(_prepared()),
        FakeProvider(
            OcrProviderResult(
                (_line("faint", 0.49, 0, 0, 20, 10),),
                ocr_ms=1,
            )
        ),
        perf_counter_ns=iter((0, 1_000_000)).__next__,
    ).execute(_frame(), OcrRecognitionOptions(confidence_threshold=0.5))

    assert (empty.status, empty.text, empty.detected_lines) == (OcrStatus.EMPTY, "", ())
    assert low.status is OcrStatus.LOW_CONFIDENCE
    assert low.text == ""
    assert len(low.detected_lines) == 1
    assert low.lines == ()
    assert low.mean_confidence is None


def test_confidence_threshold_is_inclusive() -> None:
    line = _line("edge", 0.5, 0, 0, 10, 10)
    result = RecognizeText(
        FakePreprocessor(_prepared()),
        FakeProvider(OcrProviderResult((line,), ocr_ms=0)),
        perf_counter_ns=iter((0, 0)).__next__,
    ).execute(_frame(), OcrRecognitionOptions(confidence_threshold=0.5))

    assert result.status is OcrStatus.OK
    assert result.lines == (line,)


def test_spatial_sort_groups_nearby_boxes_and_orders_rows() -> None:
    lines = (
        _line("right", 1, 50, 12, 80, 30),
        _line("next", 1, 0, 40, 30, 55),
        _line("left", 1, 0, 10, 40, 28),
    )

    assert [line.text for line in sort_ocr_lines(lines)] == ["left", "right", "next"]


def test_normalization_matches_frozen_phase_zero_contract() -> None:
    assert normalize_ocr_lines(
        ["  \uff28\uff45\uff4c\uff4c\uff4f  ", "", "world   ! "]
    ) == "Hello world!"


def test_false_options_are_rejected_instead_of_treated_as_defaults() -> None:
    use_case = RecognizeText(
        FakePreprocessor(_prepared()),
        FakeProvider(OcrProviderResult((), ocr_ms=0)),
    )

    with pytest.raises(TypeError, match="options must be OcrRecognitionOptions"):
        use_case.execute(_frame(), False)  # type: ignore[arg-type]
