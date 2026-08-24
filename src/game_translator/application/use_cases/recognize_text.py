from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter_ns

from game_translator.application.ocr_text import normalize_ocr_lines, sort_ocr_lines
from game_translator.application.ports.ocr import OcrPreprocessor, OcrProvider
from game_translator.domain.models import CapturedFrame
from game_translator.domain.ocr import (
    OcrLine,
    OcrModelVariant,
    OcrRecognitionOptions,
    OcrStatus,
)

Clock = Callable[[], int]


@dataclass(frozen=True, slots=True)
class RecognizeTextResult:
    status: OcrStatus
    text: str
    lines: tuple[OcrLine, ...]
    detected_lines: tuple[OcrLine, ...]
    mean_confidence: float | None
    confidence_threshold: float
    model: OcrModelVariant
    preprocess_ms: float
    ocr_ms: float
    model_load_ms: float
    pipeline_ms: float

    @property
    def preprocess_ocr_ms(self) -> float:
        return self.preprocess_ms + self.ocr_ms


class RecognizeText:
    """Preprocess a captured region, run OCR, then sort and normalize its text."""

    def __init__(
        self,
        preprocessor: OcrPreprocessor,
        provider: OcrProvider,
        *,
        perf_counter_ns: Clock = perf_counter_ns,
    ) -> None:
        self._preprocessor = preprocessor
        self._provider = provider
        self._perf_counter_ns = perf_counter_ns

    def execute(
        self,
        frame: CapturedFrame,
        options: OcrRecognitionOptions | None = None,
    ) -> RecognizeTextResult:
        if not isinstance(frame, CapturedFrame):
            raise TypeError("frame must be CapturedFrame.")
        settings = OcrRecognitionOptions() if options is None else options
        if not isinstance(settings, OcrRecognitionOptions):
            raise TypeError("options must be OcrRecognitionOptions.")

        started_ns = self._perf_counter_ns()
        prepared = self._preprocessor.preprocess(frame, settings.preprocess)
        provider_result = self._provider.recognize(prepared, settings.model)
        detected_lines = sort_ocr_lines(provider_result.lines)
        accepted_lines = tuple(
            line
            for line in detected_lines
            if line.confidence >= settings.confidence_threshold
        )
        text = normalize_ocr_lines(line.text for line in accepted_lines)
        pipeline_ms = (self._perf_counter_ns() - started_ns) / 1_000_000

        if not detected_lines:
            status = OcrStatus.EMPTY
        elif not accepted_lines:
            status = OcrStatus.LOW_CONFIDENCE
        else:
            status = OcrStatus.OK
        mean_confidence = (
            sum(line.confidence for line in accepted_lines) / len(accepted_lines)
            if accepted_lines
            else None
        )
        return RecognizeTextResult(
            status=status,
            text=text,
            lines=accepted_lines,
            detected_lines=detected_lines,
            mean_confidence=mean_confidence,
            confidence_threshold=settings.confidence_threshold,
            model=settings.model,
            preprocess_ms=prepared.preprocess_ms,
            ocr_ms=provider_result.ocr_ms,
            model_load_ms=provider_result.model_load_ms,
            pipeline_ms=pipeline_ms,
        )
