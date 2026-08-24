from __future__ import annotations

import math
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from time import perf_counter_ns
from typing import Protocol

from game_translator.application.auto_translation import DetectedRegionText
from game_translator.application.glossary import select_glossary_matches
from game_translator.application.plain_translation import (
    PlainTranslationPreview,
    PlainTranslationPreviewSink,
    PlainTranslationValidationError,
    validate_plain_source,
)
from game_translator.application.ports.text_replacement import TextReplacementCleaner
from game_translator.application.ports.text_source import TextSourceProvider
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.translation_cache import (
    FastCacheScope,
    TranslationCacheService,
)
from game_translator.application.use_cases.acquire_region_text import (
    AcquireRegionText,
    AcquireRegionTextRequest,
    AcquireRegionTextStatus,
)
from game_translator.application.use_cases.capture_game_region import (
    CaptureGameRegion,
)
from game_translator.application.use_cases.recognize_text import RecognizeText
from game_translator.application.use_cases.translate_plain import (
    PlainTranslationCancelled,
    TranslatePlain,
)
from game_translator.domain.context import ContextSelection
from game_translator.domain.glossary import GlossarySelection, GlossarySnapshot
from game_translator.domain.models import GameWindow, NormalizedRect
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.text_source import (
    MelonDsEndpoint,
    RegionTextSource,
    TextSourceKind,
)
from game_translator.domain.translation import (
    StreamCorrelationError,
    TranslationCorrelation,
    TranslationStage,
)

Clock = Callable[[], int]


class DefaultRegionTranslationStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    CANCELLED = "CANCELLED"
    STALE = "STALE"
    WINDOW_MINIMIZED = "WINDOW_MINIMIZED"
    BLACK_FRAME = "BLACK_FRAME"
    CAPTURE_ERROR = "CAPTURE_ERROR"
    OCR_EMPTY = "OCR_EMPTY"
    OCR_LOW_CONFIDENCE = "OCR_LOW_CONFIDENCE"
    OCR_ERROR = "OCR_ERROR"
    TEXT_SOURCE_EMPTY = "TEXT_SOURCE_EMPTY"
    TEXT_SOURCE_ERROR = "TEXT_SOURCE_ERROR"
    TRANSLATION_INVALID = "TRANSLATION_INVALID"
    CORRELATION_ERROR = "CORRELATION_ERROR"
    PROVIDER_ERROR = "PROVIDER_ERROR"


def _non_negative_ms(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field_name} must be a number.")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be a finite non-negative number.")
    return numeric


@dataclass(frozen=True, slots=True)
class DefaultRegionTranslationTimings:
    capture_ms: float = 0.0
    crop_ms: float = 0.0
    preprocess_ms: float = 0.0
    ocr_ms: float = 0.0
    model_load_ms: float = 0.0
    glossary_ms: float = 0.0
    stage1_first_token_ms: float | None = None
    stage1_first_preview_ms: float | None = None
    stage1_ai_ms: float = 0.0
    validation_ms: float = 0.0
    total_stage1_ms: float = 0.0
    text_source_ms: float = 0.0

    def __post_init__(self) -> None:
        for field_name in (
            "text_source_ms",
            "capture_ms",
            "crop_ms",
            "preprocess_ms",
            "ocr_ms",
            "model_load_ms",
            "glossary_ms",
            "stage1_ai_ms",
            "validation_ms",
            "total_stage1_ms",
        ):
            object.__setattr__(
                self,
                field_name,
                _non_negative_ms(getattr(self, field_name), field_name),
            )
        first_token = self.stage1_first_token_ms
        first_preview = self.stage1_first_preview_ms
        if first_token is not None:
            first_token = _non_negative_ms(
                first_token,
                "stage1_first_token_ms",
            )
            if first_token > self.stage1_ai_ms:
                raise ValueError(
                    "stage1_first_token_ms must not exceed stage1_ai_ms."
                )
        if first_preview is not None:
            first_preview = _non_negative_ms(
                first_preview,
                "stage1_first_preview_ms",
            )
            if first_token is None:
                raise ValueError(
                    "stage1_first_preview_ms requires stage1_first_token_ms."
                )
            if first_preview < first_token:
                raise ValueError(
                    "stage1_first_preview_ms must not precede the first token."
                )
            if first_preview > self.stage1_ai_ms:
                raise ValueError(
                    "stage1_first_preview_ms must not exceed stage1_ai_ms."
                )
        object.__setattr__(self, "stage1_first_token_ms", first_token)
        object.__setattr__(self, "stage1_first_preview_ms", first_preview)


@dataclass(frozen=True, slots=True)
class DefaultRegionTranslationRequest:
    window: GameWindow
    region: NormalizedRect
    correlation: TranslationCorrelation
    ocr_options: OcrRecognitionOptions = field(
        default_factory=OcrRecognitionOptions
    )
    glossary_snapshot: GlossarySnapshot | None = None
    context_selection: ContextSelection | None = None
    text_source: RegionTextSource = field(default_factory=RegionTextSource)
    melon_ds_endpoint: MelonDsEndpoint | None = None
    detected_text: DetectedRegionText | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.window, GameWindow):
            raise TypeError("window must be GameWindow.")
        if not isinstance(self.region, NormalizedRect):
            raise TypeError("region must be NormalizedRect.")
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if self.correlation.stage is not TranslationStage.STAGE_1:
            raise ValueError("default-region translation requires STAGE_1.")
        if len(self.correlation.regions) != 1:
            raise ValueError(
                "default-region translation requires one correlated region."
            )
        if not isinstance(self.ocr_options, OcrRecognitionOptions):
            raise TypeError("ocr_options must be OcrRecognitionOptions.")
        if self.glossary_snapshot is not None and not isinstance(
            self.glossary_snapshot,
            GlossarySnapshot,
        ):
            raise TypeError(
                "glossary_snapshot must be GlossarySnapshot or None."
            )
        if self.context_selection is not None and not isinstance(
            self.context_selection,
            ContextSelection,
        ):
            raise TypeError("context_selection must be ContextSelection or None.")
        if not isinstance(self.text_source, RegionTextSource):
            raise TypeError("text_source must be RegionTextSource.")
        if self.melon_ds_endpoint is not None and not isinstance(
            self.melon_ds_endpoint,
            MelonDsEndpoint,
        ):
            raise TypeError("melon_ds_endpoint must be MelonDsEndpoint or None.")
        if self.detected_text is not None and not isinstance(
            self.detected_text,
            DetectedRegionText,
        ):
            raise TypeError("detected_text must be DetectedRegionText or None.")


@dataclass(frozen=True, slots=True)
class DefaultRegionTranslationPreview:
    correlation: TranslationCorrelation
    source_text: str
    translation: str
    first_delta_ms: float

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(self.source_text, str) or not self.source_text.strip():
            raise ValueError("source_text must be non-empty text.")
        if not isinstance(self.translation, str) or not self.translation:
            raise ValueError("translation must be non-empty text.")
        object.__setattr__(
            self,
            "first_delta_ms",
            _non_negative_ms(self.first_delta_ms, "first_delta_ms"),
        )


class DefaultRegionTranslationPreviewSink(Protocol):
    def update(self, preview: DefaultRegionTranslationPreview) -> None: ...

    def clear(self, correlation: TranslationCorrelation) -> None: ...


@dataclass(frozen=True, slots=True)
class DefaultRegionTranslationResult:
    status: DefaultRegionTranslationStatus
    correlation: TranslationCorrelation
    source_text: str | None
    translation: str | None
    mean_confidence: float | None
    glossary_selection: GlossarySelection | None
    timings: DefaultRegionTranslationTimings
    error_type: str | None = None
    resolved_text_source: TextSourceKind | None = None
    text_source_fallback_used: bool = False
    cache_hit: bool = False
    visual_snapshot: SourceVisualSnapshot | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.status, DefaultRegionTranslationStatus):
            raise TypeError("status must be DefaultRegionTranslationStatus.")
        if not isinstance(self.correlation, TranslationCorrelation):
            raise TypeError("correlation must be TranslationCorrelation.")
        if not isinstance(self.timings, DefaultRegionTranslationTimings):
            raise TypeError("timings must be DefaultRegionTranslationTimings.")
        if self.resolved_text_source is not None and not isinstance(
            self.resolved_text_source,
            TextSourceKind,
        ):
            raise TypeError("resolved_text_source must be TextSourceKind or None.")
        if not isinstance(self.text_source_fallback_used, bool):
            raise TypeError("text_source_fallback_used must be a boolean.")
        if not isinstance(self.cache_hit, bool):
            raise TypeError("cache_hit must be a boolean.")
        if self.visual_snapshot is not None:
            if self.status is not DefaultRegionTranslationStatus.SUCCEEDED:
                raise ValueError(
                    "only successful translation may expose visual_snapshot."
                )
            if not isinstance(self.visual_snapshot, SourceVisualSnapshot):
                raise TypeError("visual_snapshot must be SourceVisualSnapshot or None.")
        if self.status is DefaultRegionTranslationStatus.SUCCEEDED:
            if not isinstance(self.source_text, str) or not self.source_text.strip():
                raise ValueError("a successful result requires source_text.")
            if not isinstance(self.translation, str) or not self.translation.strip():
                raise ValueError("a successful result requires translation.")
            if self.timings.stage1_first_token_ms is None:
                raise ValueError("a successful result requires a first-token timing.")
        elif any(
            value is not None
            for value in (
                self.source_text,
                self.translation,
                self.glossary_selection,
            )
        ):
            raise ValueError("discarded or failed results must not expose text data.")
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
        if self.glossary_selection is not None and not isinstance(
            self.glossary_selection,
            GlossarySelection,
        ):
            raise TypeError(
                "glossary_selection must be GlossarySelection or None."
            )
        if self.error_type is not None:
            if not isinstance(self.error_type, str):
                raise TypeError("error_type must be a string or None.")
            if not self.error_type or not self.error_type.isidentifier():
                raise ValueError("error_type must be a safe exception class name.")


def _checked_bool(value: object, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{field_name} must return a boolean.")
    return value


class _PipelinePreviewAdapter(PlainTranslationPreviewSink):
    def __init__(
        self,
        delegate: DefaultRegionTranslationPreviewSink | None,
        *,
        source_text: str,
        discard_status: Callable[[], DefaultRegionTranslationStatus | None],
    ) -> None:
        self._delegate = delegate
        self._source_text = source_text
        self._discard_status = discard_status
        self._cleared = False

    def update(self, preview: PlainTranslationPreview) -> None:
        if self._delegate is None:
            return
        if self._discard_status() is not None:
            raise PlainTranslationCancelled("plain translation was discarded")
        self._delegate.update(
            DefaultRegionTranslationPreview(
                correlation=preview.correlation,
                source_text=self._source_text,
                translation=preview.translation,
                first_delta_ms=preview.first_delta_ms,
            )
        )

    def clear(self, correlation: TranslationCorrelation) -> None:
        if self._delegate is None or self._cleared:
            return
        self._delegate.clear(correlation)
        self._cleared = True


class TranslateDefaultRegion:
    """Run capture, OCR, optional glossary selection, and plain translation."""

    def __init__(
        self,
        capture: CaptureGameRegion,
        recognize: RecognizeText | Callable[[], RecognizeText],
        translate: TranslatePlain,
        *,
        text_source_provider: TextSourceProvider | None = None,
        text_replacement_cleaner: TextReplacementCleaner | None = None,
        translation_cache: TranslationCacheService | None = None,
        cache_scope_resolver: Callable[[str], FastCacheScope | None] | None = None,
        perf_counter_ns: Clock = perf_counter_ns,
    ) -> None:
        if not isinstance(capture, CaptureGameRegion):
            raise TypeError("capture must be CaptureGameRegion.")
        if not isinstance(recognize, RecognizeText) and not callable(recognize):
            raise TypeError("recognize must be RecognizeText or a lazy factory.")
        if not isinstance(translate, TranslatePlain):
            raise TypeError("translate must be TranslatePlain.")
        if not callable(perf_counter_ns):
            raise TypeError("perf_counter_ns must be callable.")
        if translation_cache is not None and not isinstance(
            translation_cache,
            TranslationCacheService,
        ):
            raise TypeError("translation_cache must be TranslationCacheService or None.")
        if cache_scope_resolver is not None and not callable(cache_scope_resolver):
            raise TypeError("cache_scope_resolver must be callable or None.")
        if (translation_cache is None) != (cache_scope_resolver is None):
            raise ValueError(
                "translation_cache and cache_scope_resolver must be configured together."
            )
        self._acquire_text = AcquireRegionText(
            text_source_provider,
            capture,
            recognize,
            text_replacement_cleaner=text_replacement_cleaner,
            perf_counter_ns=perf_counter_ns,
        )
        self._translate = translate
        self._translation_cache = translation_cache
        self._cache_scope_resolver = cache_scope_resolver
        self._perf_counter_ns = perf_counter_ns

    def execute(
        self,
        request: DefaultRegionTranslationRequest,
        *,
        is_cancelled: Callable[[], bool],
        is_current: Callable[[TranslationCorrelation], bool],
        preview_sink: DefaultRegionTranslationPreviewSink | None = None,
    ) -> DefaultRegionTranslationResult:
        if not isinstance(request, DefaultRegionTranslationRequest):
            raise TypeError("request must be DefaultRegionTranslationRequest.")
        if not callable(is_cancelled):
            raise TypeError("is_cancelled must be callable.")
        if not callable(is_current):
            raise TypeError("is_current must be callable.")
        if preview_sink is not None and (
            not callable(getattr(preview_sink, "update", None))
            or not callable(getattr(preview_sink, "clear", None))
        ):
            raise TypeError("preview_sink must provide callable update and clear methods.")

        correlation = request.correlation
        started_ns = self._perf_counter_ns()
        text_source_ms = capture_ms = crop_ms = preprocess_ms = ocr_ms = 0.0
        model_load_ms = glossary_ms = stage1_ai_ms = validation_ms = 0.0
        first_token_ms: float | None = None
        first_preview_ms: float | None = None
        mean_confidence: float | None = None
        resolved_text_source: TextSourceKind | None = None
        text_source_fallback_used = False
        cache_hit = False
        visual_snapshot: SourceVisualSnapshot | None = None
        preview_adapter: _PipelinePreviewAdapter | None = None

        def discard_status() -> DefaultRegionTranslationStatus | None:
            if _checked_bool(is_cancelled(), "is_cancelled"):
                return DefaultRegionTranslationStatus.CANCELLED
            if not _checked_bool(is_current(correlation), "is_current"):
                return DefaultRegionTranslationStatus.STALE
            return None

        def finish(
            status: DefaultRegionTranslationStatus,
            *,
            source_text: str | None = None,
            translation: str | None = None,
            glossary_selection: GlossarySelection | None = None,
            error: Exception | None = None,
            safe_error_type: str | None = None,
        ) -> DefaultRegionTranslationResult:
            if status is not DefaultRegionTranslationStatus.SUCCEEDED:
                if preview_adapter is not None:
                    with suppress(Exception):
                        preview_adapter.clear(correlation)
                elif preview_sink is not None:
                    with suppress(Exception):
                        preview_sink.clear(correlation)
                source_text = None
                translation = None
                glossary_selection = None
            timings = DefaultRegionTranslationTimings(
                text_source_ms=text_source_ms,
                capture_ms=capture_ms,
                crop_ms=crop_ms,
                preprocess_ms=preprocess_ms,
                ocr_ms=ocr_ms,
                model_load_ms=model_load_ms,
                glossary_ms=glossary_ms,
                stage1_first_token_ms=first_token_ms,
                stage1_first_preview_ms=first_preview_ms,
                stage1_ai_ms=stage1_ai_ms,
                validation_ms=validation_ms,
                total_stage1_ms=(self._perf_counter_ns() - started_ns)
                / 1_000_000,
            )
            return DefaultRegionTranslationResult(
                status=status,
                correlation=correlation,
                source_text=source_text,
                translation=translation,
                mean_confidence=mean_confidence,
                glossary_selection=glossary_selection,
                timings=timings,
                error_type=(
                    safe_error_type
                    if safe_error_type is not None
                    else (None if error is None else type(error).__name__)
                ),
                resolved_text_source=(
                    resolved_text_source
                    if status is DefaultRegionTranslationStatus.SUCCEEDED
                    else None
                ),
                text_source_fallback_used=text_source_fallback_used,
                cache_hit=cache_hit,
                visual_snapshot=(
                    visual_snapshot
                    if status is DefaultRegionTranslationStatus.SUCCEEDED
                    else None
                ),
            )

        discarded = discard_status()
        if discarded is not None:
            return finish(discarded)

        acquisition_statuses = {
            AcquireRegionTextStatus.WINDOW_MINIMIZED: (
                DefaultRegionTranslationStatus.WINDOW_MINIMIZED
            ),
            AcquireRegionTextStatus.BLACK_FRAME: (
                DefaultRegionTranslationStatus.BLACK_FRAME
            ),
            AcquireRegionTextStatus.CAPTURE_ERROR: (
                DefaultRegionTranslationStatus.CAPTURE_ERROR
            ),
            AcquireRegionTextStatus.OCR_EMPTY: (
                DefaultRegionTranslationStatus.OCR_EMPTY
            ),
            AcquireRegionTextStatus.OCR_LOW_CONFIDENCE: (
                DefaultRegionTranslationStatus.OCR_LOW_CONFIDENCE
            ),
            AcquireRegionTextStatus.OCR_ERROR: (
                DefaultRegionTranslationStatus.OCR_ERROR
            ),
            AcquireRegionTextStatus.MELONDS_EMPTY: (
                DefaultRegionTranslationStatus.TEXT_SOURCE_EMPTY
            ),
            AcquireRegionTextStatus.MELONDS_ERROR: (
                DefaultRegionTranslationStatus.TEXT_SOURCE_ERROR
            ),
        }
        if request.detected_text is None:
            acquired = self._acquire_text.execute(
                AcquireRegionTextRequest(
                    window=request.window,
                    region=request.region,
                    text_source=request.text_source,
                    melon_ds_endpoint=request.melon_ds_endpoint,
                    ocr_options=request.ocr_options,
                ),
                is_cancelled=lambda: discard_status() is not None,
            )
            text_source_ms = acquired.timings.melon_ds_ms
            capture_ms = acquired.timings.capture_ms
            crop_ms = acquired.timings.crop_ms
            preprocess_ms = acquired.timings.preprocess_ms
            ocr_ms = acquired.timings.ocr_ms
            model_load_ms = acquired.timings.model_load_ms
            mean_confidence = acquired.mean_confidence
            resolved_text_source = acquired.resolved_kind
            text_source_fallback_used = acquired.fallback_used
            visual_snapshot = acquired.visual_snapshot
            discarded = discard_status()
            if discarded is not None:
                return finish(discarded)
            if acquired.status is AcquireRegionTextStatus.CANCELLED:
                return finish(DefaultRegionTranslationStatus.CANCELLED)
            if acquired.status is not AcquireRegionTextStatus.SUCCEEDED:
                return finish(
                    acquisition_statuses[acquired.status],
                    safe_error_type=acquired.error_type,
                )
            source_text = acquired.text
            if source_text is None:  # guarded by AcquireRegionTextResult
                return finish(DefaultRegionTranslationStatus.TEXT_SOURCE_EMPTY)
        else:
            detected = request.detected_text
            source_text = detected.text
            text_source_ms = detected.text_source_ms
            capture_ms = detected.capture_ms
            crop_ms = detected.crop_ms
            preprocess_ms = detected.preprocess_ms
            ocr_ms = detected.ocr_ms
            model_load_ms = detected.model_load_ms
            mean_confidence = detected.mean_confidence
            resolved_text_source = detected.resolved_text_source
            visual_snapshot = detected.visual_snapshot
        try:
            validate_plain_source(source_text)
        except (TypeError, ValueError) as error:
            return finish(
                DefaultRegionTranslationStatus.TRANSLATION_INVALID,
                error=error,
            )

        glossary_selection: GlossarySelection | None = None
        if request.glossary_snapshot is not None:
            glossary_started_ns = self._perf_counter_ns()
            glossary_selection = select_glossary_matches(
                source_text,
                request.glossary_snapshot,
            )
            glossary_ms = (
                self._perf_counter_ns() - glossary_started_ns
            ) / 1_000_000
        discarded = discard_status()
        if discarded is not None:
            return finish(discarded)

        cache_scope = (
            None
            if self._cache_scope_resolver is None
            else self._cache_scope_resolver(correlation.regions[0].region_id)
        )
        if cache_scope is not None and not isinstance(cache_scope, FastCacheScope):
            raise TypeError("cache_scope_resolver must return FastCacheScope or None.")
        if self._translation_cache is not None and cache_scope is not None:
            cache_started_ns = self._perf_counter_ns()
            try:
                cached_translation = self._translation_cache.lookup_fast(
                    cache_scope,
                    source_text,
                    context_selection=request.context_selection,
                    glossary_selection=glossary_selection,
                )
            except Exception:
                cached_translation = None
            cache_elapsed_ms = (
                self._perf_counter_ns() - cache_started_ns
            ) / 1_000_000
            discarded = discard_status()
            if discarded is not None:
                return finish(discarded)
            if cached_translation is not None:
                cache_hit = True
                first_token_ms = cache_elapsed_ms
                stage1_ai_ms = cache_elapsed_ms
                if preview_sink is not None:
                    first_preview_ms = cache_elapsed_ms
                    preview_sink.update(
                        DefaultRegionTranslationPreview(
                            correlation=correlation,
                            source_text=source_text,
                            translation=cached_translation,
                            first_delta_ms=cache_elapsed_ms,
                        )
                    )
                return finish(
                    DefaultRegionTranslationStatus.SUCCEEDED,
                    source_text=source_text,
                    translation=cached_translation,
                    glossary_selection=glossary_selection,
                )

        preview_adapter = _PipelinePreviewAdapter(
            preview_sink,
            source_text=source_text,
            discard_status=discard_status,
        )
        translation_started_ns = self._perf_counter_ns()
        try:
            translated = self._translate.execute(
                correlation,
                source_text,
                is_cancelled=lambda: discard_status() is not None,
                glossary_matches=glossary_selection,
                context_selection=request.context_selection,
                preview_sink=preview_adapter if preview_sink is not None else None,
            )
        except PlainTranslationCancelled as error:
            stage1_ai_ms = (
                self._perf_counter_ns() - translation_started_ns
            ) / 1_000_000
            discarded = discard_status()
            return finish(
                DefaultRegionTranslationStatus.PROVIDER_ERROR
                if discarded is None
                else discarded,
                error=None if discarded is not None else error,
            )
        except StreamCorrelationError as error:
            stage1_ai_ms = (
                self._perf_counter_ns() - translation_started_ns
            ) / 1_000_000
            return finish(
                DefaultRegionTranslationStatus.CORRELATION_ERROR,
                error=error,
            )
        except PlainTranslationValidationError as error:
            stage1_ai_ms = (
                self._perf_counter_ns() - translation_started_ns
            ) / 1_000_000
            return finish(
                DefaultRegionTranslationStatus.TRANSLATION_INVALID,
                error=error,
            )
        except Exception as error:
            stage1_ai_ms = (
                self._perf_counter_ns() - translation_started_ns
            ) / 1_000_000
            discarded = discard_status()
            return finish(
                DefaultRegionTranslationStatus.PROVIDER_ERROR
                if discarded is None
                else discarded,
                error=None if discarded is not None else error,
            )

        first_token_ms = translated.timings.first_delta_ms
        first_preview_ms = translated.timings.first_preview_ms
        stage1_ai_ms = translated.timings.stream_ms
        validation_ms = translated.timings.validation_ms
        discarded = discard_status()
        if discarded is not None:
            return finish(discarded)
        if self._translation_cache is not None and cache_scope is not None:
            with suppress(Exception):
                self._translation_cache.store_fast(
                    cache_scope,
                    source_text,
                    translated.translation,
                    context_selection=request.context_selection,
                    glossary_selection=glossary_selection,
                )
        return finish(
            DefaultRegionTranslationStatus.SUCCEEDED,
            source_text=source_text,
            translation=translated.translation,
            glossary_selection=glossary_selection,
        )


__all__ = [
    "DefaultRegionTranslationPreview",
    "DefaultRegionTranslationPreviewSink",
    "DefaultRegionTranslationRequest",
    "DefaultRegionTranslationResult",
    "DefaultRegionTranslationStatus",
    "DefaultRegionTranslationTimings",
    "TranslateDefaultRegion",
]
