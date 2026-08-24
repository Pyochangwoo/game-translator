from __future__ import annotations

import numpy as np

from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.domain.models import CapturedFrame
from game_translator.domain.ocr import (
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
    OcrStatus,
)
from game_translator.infrastructure.ocr.benchmark import (
    OcrBenchmarkSample,
    OcrBenchmarkScope,
    summarize_ocr_benchmark,
)
from game_translator.infrastructure.ocr.paddle import PaddleOcrProvider
from game_translator.infrastructure.ocr.preprocess import OpenCvOcrPreprocessor


class InjectedPaddleEngine:
    def __init__(self) -> None:
        self.input_shape: tuple[int, ...] | None = None

    def predict(self, *, input: np.ndarray) -> list[dict[str, object]]:
        self.input_shape = input.shape
        return [
            {
                "res": {
                    "rec_texts": ["trail !", "Moonlit"],
                    "rec_scores": np.array([0.91, 0.97], dtype=np.float32),
                    "rec_polys": np.array(
                        [
                            [[60, 10], [110, 10], [110, 30], [60, 30]],
                            [[0, 11], [50, 11], [50, 31], [0, 31]],
                        ],
                        dtype=np.int16,
                    ),
                }
            }
        ]


def test_opencv_to_injected_paddle_pipeline_is_non_gate_and_dependency_isolated() -> None:
    pixels = bytes((20, 30, 40, 255)) * (4 * 2)
    frame = CapturedFrame(
        width=4,
        height=2,
        stride=16,
        data=pixels,
        capture_ms=1,
    )
    engine = InjectedPaddleEngine()
    provider = PaddleOcrProvider(
        engine_factory=lambda model: engine,
        perf_counter_ns=iter((0, 2_000_000, 3_000_000, 7_000_000)).__next__,
    )
    use_case = RecognizeText(
        OpenCvOcrPreprocessor(
            perf_counter_ns=iter((0, 1_000_000)).__next__,
        ),
        provider,
        perf_counter_ns=iter((0, 8_000_000)).__next__,
    )

    result = use_case.execute(
        frame,
        OcrRecognitionOptions(
            model=OcrModelVariant.TINY,
            confidence_threshold=0.5,
            preprocess=OcrPreprocessOptions(scale=1, grayscale=False),
        ),
    )
    benchmark = summarize_ocr_benchmark(
        (
            OcrBenchmarkSample(
                sample_id="synthetic-injected-001",
                expected_text="Moonlit trail!",
                actual_text=result.text,
                preprocess_ms=result.preprocess_ms,
                ocr_ms=result.ocr_ms,
            ),
        ),
        scope=OcrBenchmarkScope.SYNTHETIC_NON_GATE,
        warm_up_count=0,
    )

    assert result.status is OcrStatus.OK
    assert result.text == "Moonlit trail!"
    assert engine.input_shape == (2, 4, 3)
    assert (result.preprocess_ms, result.model_load_ms, result.ocr_ms) == (1.0, 2.0, 4.0)
    assert benchmark.exact_match_rate == 1.0
    assert benchmark.gate_eligible is False
    assert benchmark.phase_gate_passed is None
