from __future__ import annotations

import math
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from time import perf_counter_ns

from game_translator.application.ports.text_replacement import TextReplacementCleaner
from game_translator.application.ports.text_source import (
    TextSourceCancelled,
    TextSourceProvider,
)
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.use_cases.capture_game_region import (
    CaptureGameRegion,
)
from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.domain.errors import WindowMinimizedError
from game_translator.domain.models import GameWindow, NormalizedRect
from game_translator.domain.ocr import OcrRecognitionOptions, OcrStatus
from game_translator.domain.text_source import (
    MelonDsEndpoint,
    RegionTextSource,
    TextSourceKind,
)

Clock = Callable[[], int]


class AcquireRegionTextStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    CANCELLED = "CANCELLED"
    MELONDS_EMPTY = "MELONDS_EMPTY"
    MELONDS_ERROR = "MELONDS_ERROR"
    WINDOW_MINIMIZED = "WINDOW_MINIMIZED"
    BLACK_FRAME = "BLACK_FRAME"
    CAPTURE_ERROR = "CAPTURE_ERROR"
    OCR_EMPTY = "OCR_EMPTY"
    OCR_LOW_CONFIDENCE = "OCR_LOW_CONFIDENCE"
    OCR_ERROR = "OCR_ERROR"


def _non_negative_ms(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be a finite non-negative number.")
    return numeric


@dataclass(frozen=True, slots=True)
class AcquireRegionTextTimings:
    melon_ds_ms: float = 0.0
    capture_ms: float = 0.0
    crop_ms: float = 0.0
    preprocess_ms: float = 0.0
    ocr_ms: float = 0.0
    model_load_ms: float = 0.0
    total_ms: float = 0.0

    def __post_init__(self) -> None:
        for field_name in (
            "melon_ds_ms",
            "capture_ms",
            "crop_ms",
            "preprocess_ms",
            "ocr_ms",
            "model_load_ms",
            "total_ms",
        ):
            object.__setattr__(
                self,
                field_name,
                _non_negative_ms(getattr(self, field_name), field_name),
            )


@dataclass(frozen=True, slots=True)
class AcquireRegionTextRequest:
    window: GameWindow
    region: NormalizedRect
    text_source: RegionTextSource = field(default_factory=RegionTextSource)
    melon_ds_endpoint: MelonDsEndpoint | None = None
    ocr_options: OcrRecognitionOptions = field(
        default_factory=OcrRecognitionOptions
    )

    def __post_init__(self) -> None:
        if not isinstance(self.window, GameWindow):
            raise TypeError("window must be GameWindow.")
        if not isinstance(self.region, NormalizedRect):
            raise TypeError("region must be NormalizedRect.")
        if not isinstance(self.text_source, RegionTextSource):
            raise TypeError("text_source must be RegionTextSource.")
        if self.melon_ds_endpoint is not None and not isinstance(
            self.melon_ds_endpoint,
            MelonDsEndpoint,
        ):
            raise TypeError("melon_ds_endpoint must be MelonDsEndpoint or None.")
        if not isinstance(self.ocr_options, OcrRecognitionOptions):
            raise TypeError("ocr_options must be OcrRecognitionOptions.")


@dataclass(frozen=True, slots=True)
class AcquireRegionTextResult:
    status: AcquireRegionTextStatus
    requested_kind: TextSourceKind
    resolved_kind: TextSourceKind | None
    text: str | None
    mean_confidence: float | None
    fallback_used: bool
    timings: AcquireRegionTextTimings
    error_type: str | None = None
    visual_snapshot: SourceVisualSnapshot | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.status, AcquireRegionTextStatus):
            raise TypeError("status must be AcquireRegionTextStatus.")
        if not isinstance(self.requested_kind, TextSourceKind):
            raise TypeError("requested_kind must be TextSourceKind.")
        if self.resolved_kind is not None and not isinstance(
            self.resolved_kind,
            TextSourceKind,
        ):
            raise TypeError("resolved_kind must be TextSourceKind or None.")
        if not isinstance(self.fallback_used, bool):
            raise TypeError("fallback_used must be a boolean.")
        if not isinstance(self.timings, AcquireRegionTextTimings):
            raise TypeError("timings must be AcquireRegionTextTimings.")
        if self.status is AcquireRegionTextStatus.SUCCEEDED:
            if self.resolved_kind is None:
                raise ValueError("a successful result requires resolved_kind.")
            if not isinstance(self.text, str) or not self.text.strip():
                raise ValueError("a successful result requires non-empty text.")
        elif self.text is not None or self.resolved_kind is not None:
            raise ValueError("failed or cancelled results must not expose text.")
        if self.mean_confidence is not None:
            if isinstance(self.mean_confidence, bool) or not isinstance(
                self.mean_confidence,
                (int, float),
            ):
                raise TypeError("mean_confidence must be a number or None.")
            confidence = float(self.mean_confidence)
            if not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("mean_confidence must be between 0 and 1.")
            object.__setattr__(self, "mean_confidence", confidence)
        if self.error_type is not None:
            if not isinstance(self.error_type, str):
                raise TypeError("error_type must be a string or None.")
            if not self.error_type or not self.error_type.isidentifier():
                raise ValueError("error_type must be a safe exception class name.")
        if self.visual_snapshot is not None:
            if self.status is not AcquireRegionTextStatus.SUCCEEDED:
                raise ValueError(
                    "only successful acquisition may expose visual_snapshot."
                )
            if not isinstance(self.visual_snapshot, SourceVisualSnapshot):
                raise TypeError("visual_snapshot must be SourceVisualSnapshot or None.")


class AcquireRegionText:
    """Acquire validated source text from melonDS or the existing OCR lane."""

    def __init__(
        self,
        text_source_provider: TextSourceProvider | None,
        capture: CaptureGameRegion,
        recognize: RecognizeText | Callable[[], RecognizeText],
        *,
        text_replacement_cleaner: TextReplacementCleaner | None = None,
        perf_counter_ns: Clock = perf_counter_ns,
    ) -> None:
        if text_source_provider is not None and not callable(
            getattr(text_source_provider, "read", None)
        ):
            raise TypeError("text_source_provider must provide read() or be None.")
        if not callable(getattr(capture, "execute", None)):
            raise TypeError("capture must provide execute().")
        recognize_is_executor = callable(getattr(recognize, "execute", None))
        if not recognize_is_executor and not callable(recognize):
            raise TypeError("recognize must be RecognizeText or a lazy factory.")
        if not callable(perf_counter_ns):
            raise TypeError("perf_counter_ns must be callable.")
        if text_replacement_cleaner is not None and not callable(
            getattr(text_replacement_cleaner, "clean", None)
        ):
            raise TypeError("text_replacement_cleaner must provide clean() or be None.")
        self._text_source_provider = text_source_provider
        self._capture = capture
        self._recognize: RecognizeText | None = (
            recognize if recognize_is_executor else None  # type: ignore[assignment]
        )
        self._recognize_factory: Callable[[], RecognizeText] | None = (
            recognize if not recognize_is_executor else None  # type: ignore[assignment]
        )
        self._recognize_lock = threading.Lock()
        self._perf_counter_ns = perf_counter_ns
        self._text_replacement_cleaner = text_replacement_cleaner

    def execute(
        self,
        request: AcquireRegionTextRequest,
        *,
        is_cancelled: Callable[[], bool],
    ) -> AcquireRegionTextResult:
        if not isinstance(request, AcquireRegionTextRequest):
            raise TypeError("request must be AcquireRegionTextRequest.")
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")

        started_ns = self._perf_counter_ns()
        requested_kind = request.text_source.kind
        fallback_used = False
        melon_ds_ms = capture_ms = crop_ms = 0.0
        preprocess_ms = ocr_ms = model_load_ms = 0.0
        mean_confidence: float | None = None
        visual_snapshot: SourceVisualSnapshot | None = None

        def cancelled() -> bool:
            value = is_cancelled()
            if not isinstance(value, bool):
                raise TypeError("is_cancelled must return a boolean.")
            return value

        def finish(
            status: AcquireRegionTextStatus,
            *,
            resolved_kind: TextSourceKind | None = None,
            text: str | None = None,
            error: Exception | None = None,
        ) -> AcquireRegionTextResult:
            if status is not AcquireRegionTextStatus.SUCCEEDED:
                resolved_kind = None
                text = None
            return AcquireRegionTextResult(
                status=status,
                requested_kind=requested_kind,
                resolved_kind=resolved_kind,
                text=text,
                mean_confidence=mean_confidence,
                fallback_used=fallback_used,
                timings=AcquireRegionTextTimings(
                    melon_ds_ms=melon_ds_ms,
                    capture_ms=capture_ms,
                    crop_ms=crop_ms,
                    preprocess_ms=preprocess_ms,
                    ocr_ms=ocr_ms,
                    model_load_ms=model_load_ms,
                    total_ms=(self._perf_counter_ns() - started_ns)
                    / 1_000_000,
                ),
                error_type=None if error is None else type(error).__name__,
                visual_snapshot=(
                    visual_snapshot
                    if status is AcquireRegionTextStatus.SUCCEEDED
                    else None
                ),
            )

        if cancelled():
            return finish(AcquireRegionTextStatus.CANCELLED)

        if requested_kind is TextSourceKind.MELONDS_GDB:
            binding = request.text_source.melon_ds
            endpoint = request.melon_ds_endpoint
            melon_started_ns = self._perf_counter_ns()
            try:
                if self._text_source_provider is None or endpoint is None:
                    raise RuntimeError("melonDS text source is unavailable")
                if binding is None:
                    raise RuntimeError("melonDS memory binding is unavailable")
                source_result = self._text_source_provider.read(
                    endpoint,
                    binding,
                    is_cancelled=cancelled,
                )
                melon_ds_ms = source_result.read_ms
            except TextSourceCancelled as error:
                melon_ds_ms = (
                    self._perf_counter_ns() - melon_started_ns
                ) / 1_000_000
                return finish(AcquireRegionTextStatus.CANCELLED, error=error)
            except Exception as error:
                melon_ds_ms = (
                    self._perf_counter_ns() - melon_started_ns
                ) / 1_000_000
                if cancelled():
                    return finish(AcquireRegionTextStatus.CANCELLED)
                if not request.text_source.fallback_to_ocr:
                    return finish(
                        AcquireRegionTextStatus.MELONDS_ERROR,
                        error=error,
                    )
                fallback_used = True
            else:
                if cancelled():
                    return finish(AcquireRegionTextStatus.CANCELLED)
                if source_result.text.strip():
                    return finish(
                        AcquireRegionTextStatus.SUCCEEDED,
                        resolved_kind=TextSourceKind.MELONDS_GDB,
                        text=source_result.text,
                    )
                if not request.text_source.fallback_to_ocr:
                    return finish(AcquireRegionTextStatus.MELONDS_EMPTY)
                fallback_used = True

        if cancelled():
            return finish(AcquireRegionTextStatus.CANCELLED)

        try:
            captured = self._capture.execute(request.window, request.region)
        except WindowMinimizedError as error:
            return finish(
                AcquireRegionTextStatus.WINDOW_MINIMIZED,
                error=error,
            )
        except Exception as error:
            if cancelled():
                return finish(AcquireRegionTextStatus.CANCELLED)
            return finish(AcquireRegionTextStatus.CAPTURE_ERROR, error=error)
        capture_ms = captured.capture_ms
        crop_ms = captured.crop_ms
        if cancelled():
            return finish(AcquireRegionTextStatus.CANCELLED)
        if captured.black_frame:
            return finish(AcquireRegionTextStatus.BLACK_FRAME)

        try:
            recognized = self._get_recognize().execute(
                captured.frame,
                request.ocr_options,
            )
        except Exception as error:
            if cancelled():
                return finish(AcquireRegionTextStatus.CANCELLED)
            return finish(AcquireRegionTextStatus.OCR_ERROR, error=error)
        preprocess_ms = recognized.preprocess_ms
        ocr_ms = recognized.ocr_ms
        model_load_ms = recognized.model_load_ms
        mean_confidence = recognized.mean_confidence
        if cancelled():
            return finish(AcquireRegionTextStatus.CANCELLED)
        if recognized.status is OcrStatus.EMPTY:
            return finish(AcquireRegionTextStatus.OCR_EMPTY)
        if recognized.status is OcrStatus.LOW_CONFIDENCE:
            return finish(AcquireRegionTextStatus.OCR_LOW_CONFIDENCE)
        if not recognized.text.strip():
            return finish(AcquireRegionTextStatus.OCR_EMPTY)
        cleaner = self._text_replacement_cleaner
        if cleaner is not None:
            try:
                visual_snapshot = cleaner.clean(
                    captured.frame,
                    captured.pixel_rect,
                    recognized.lines,
                    coordinate_scale=request.ocr_options.preprocess.scale,
                )
            except Exception:
                visual_snapshot = None
        return finish(
            AcquireRegionTextStatus.SUCCEEDED,
            resolved_kind=TextSourceKind.SCREEN_OCR,
            text=recognized.text,
        )

    def _get_recognize(self) -> RecognizeText:
        recognize = self._recognize
        if recognize is not None:
            return recognize
        with self._recognize_lock:
            recognize = self._recognize
            if recognize is not None:
                return recognize
            factory = self._recognize_factory
            if factory is None:  # pragma: no cover - constructor invariant
                raise RuntimeError("OCR recognizer factory is unavailable")
            recognize = factory()
            if not callable(getattr(recognize, "execute", None)):
                raise TypeError("recognize factory must return an OCR executor.")
            self._recognize = recognize  # type: ignore[assignment]
            return recognize  # type: ignore[return-value]


__all__ = [
    "AcquireRegionText",
    "AcquireRegionTextRequest",
    "AcquireRegionTextResult",
    "AcquireRegionTextStatus",
    "AcquireRegionTextTimings",
]
