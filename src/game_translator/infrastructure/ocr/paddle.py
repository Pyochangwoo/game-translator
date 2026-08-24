from __future__ import annotations

import importlib
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from numbers import Real
from threading import RLock
from types import ModuleType
from typing import Any

import numpy as np

from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.ocr import (
    OcrBounds,
    OcrError,
    OcrLine,
    OcrModelVariant,
    OcrPixelFormat,
    OcrProviderResult,
    PreparedOcrImage,
)
from game_translator.infrastructure.packaging.resources import (
    PADDLE_MODEL_DIRECTORY_NAMES,
    InstallResourceLocator,
    PaddleModelDirectories,
)

Clock = Callable[[], int]
EngineFactory = Callable[[OcrModelVariant], object]
ModuleImporter = Callable[[str], ModuleType | object]

PADDLE_MODEL_NAMES = PADDLE_MODEL_DIRECTORY_NAMES


class PaddleOcrProvider:
    """Lazy, model-specific PaddleOCR 3.x adapter."""

    def __init__(
        self,
        *,
        engine_factory: EngineFactory | None = None,
        module_importer: ModuleImporter = importlib.import_module,
        engine_options: Mapping[str, object] | None = None,
        resources: InstallResourceLocator | None = None,
        allow_legacy_model_names: bool = False,
        perf_counter_ns: Clock = time.perf_counter_ns,
    ) -> None:
        if engine_factory is not None and not callable(engine_factory):
            raise TypeError("engine_factory must be callable.")
        if not callable(module_importer):
            raise TypeError("module_importer must be callable.")
        if engine_options is not None and (
            not isinstance(engine_options, Mapping)
            or any(not isinstance(key, str) for key in engine_options)
        ):
            raise TypeError("engine_options must be a mapping with string keys.")
        if not callable(perf_counter_ns):
            raise TypeError("perf_counter_ns must be callable.")
        if resources is not None and not isinstance(resources, InstallResourceLocator):
            raise TypeError("resources must be InstallResourceLocator or None.")
        if not isinstance(allow_legacy_model_names, bool):
            raise TypeError("allow_legacy_model_names must be a boolean.")
        if (
            resources is not None
            and resources.packaged
            and allow_legacy_model_names
        ):
            raise ValueError(
                "Packaged OCR cannot enable legacy model-name download fallback."
            )
        self._module_importer = module_importer
        self._engine_options = dict(engine_options or {})
        self._resources = resources
        self._allow_legacy_model_names = allow_legacy_model_names
        if engine_factory is None:
            self._validate_resource_policy()
        self._engine_factory = engine_factory or self._create_default_engine
        self._perf_counter_ns = perf_counter_ns
        self._engines: dict[OcrModelVariant, object] = {}
        self._lock = RLock()

    def is_loaded(self, model: OcrModelVariant) -> bool:
        if not isinstance(model, OcrModelVariant):
            raise TypeError("model must be OcrModelVariant.")
        with self._lock:
            return model in self._engines

    def recognize(
        self,
        image: PreparedOcrImage,
        model: OcrModelVariant,
    ) -> OcrProviderResult:
        if not isinstance(image, PreparedOcrImage):
            raise TypeError("image must be PreparedOcrImage.")
        if not isinstance(model, OcrModelVariant):
            raise TypeError("model must be OcrModelVariant.")
        array = _prepared_image_array(image)

        with self._lock:
            model_load_ms = 0.0
            engine = self._engines.get(model)
            if engine is None:
                load_started_ns = self._perf_counter_ns()
                try:
                    engine = self._engine_factory(model)
                except CapabilityUnavailable:
                    raise
                except (ImportError, ModuleNotFoundError) as error:
                    raise CapabilityUnavailable(
                        "ocr",
                        "PaddleOCR runtime is not installed.",
                    ) from error
                except Exception as error:
                    raise OcrError(
                        f"Failed to initialize {model.value} OCR engine."
                    ) from error
                if not callable(getattr(engine, "predict", None)):
                    raise OcrError("PaddleOCR engine must provide predict(input=...).")
                model_load_ms = (
                    self._perf_counter_ns() - load_started_ns
                ) / 1_000_000
                self._engines[model] = engine

            ocr_started_ns = self._perf_counter_ns()
            try:
                raw_result = engine.predict(input=array)
                result_items = _materialize_result_items(raw_result)
                lines = _parse_paddle_results(result_items)
            except OcrError:
                raise
            except Exception as error:
                raise OcrError(f"{model.value} OCR inference failed.") from error
            ocr_ms = (self._perf_counter_ns() - ocr_started_ns) / 1_000_000

        return OcrProviderResult(
            lines=lines,
            ocr_ms=ocr_ms,
            model_load_ms=model_load_ms,
        )

    def _create_default_engine(self, model: OcrModelVariant) -> object:
        model_directories = self._model_directories(model)
        try:
            paddleocr = self._module_importer("paddleocr")
        except (ImportError, ModuleNotFoundError) as error:
            raise CapabilityUnavailable(
                "ocr",
                "PaddleOCR 3.7 runtime is not installed.",
            ) from error
        engine_class = getattr(paddleocr, "PaddleOCR", None)
        if not callable(engine_class):
            raise CapabilityUnavailable(
                "ocr",
                "The installed paddleocr module has no PaddleOCR engine.",
            )
        detection_name, recognition_name = PADDLE_MODEL_NAMES[model]
        # PaddlePaddle 3.3.x has a confirmed oneDNN/PIR incompatibility on CPU
        # for these models. Keep the stable kernel path as the Windows default;
        # callers can explicitly override it when a fixed runtime is verified.
        options = {"device": "cpu", "enable_mkldnn": False}
        options.update(self._engine_options)
        options.update(
            {
                "use_doc_orientation_classify": False,
                "use_doc_unwarping": False,
                "use_textline_orientation": False,
                "engine": "paddle_static",
                "text_detection_model_name": detection_name,
                "text_recognition_model_name": recognition_name,
                "text_rec_score_thresh": 0.0,
            }
        )
        if model_directories is not None:
            options.update(
                {
                    "text_detection_model_dir": str(model_directories.detection),
                    "text_recognition_model_dir": str(model_directories.recognition),
                }
            )
        return engine_class(**options)

    def _validate_resource_policy(self) -> None:
        resources = self._resources
        if resources is not None:
            missing = resources.missing_paddle_model_directories()
            if not missing or self._allow_legacy_model_names:
                return
            raise CapabilityUnavailable(
                "ocr",
                "Bundled OCR model directories are incomplete: " + ", ".join(missing),
            )
        if self._allow_legacy_model_names:
            return
        raise CapabilityUnavailable(
            "ocr",
            "Bundled OCR model directories are required; development downloads "
            "require explicit legacy opt-in.",
        )

    def _model_directories(
        self,
        model: OcrModelVariant,
    ) -> PaddleModelDirectories | None:
        resources = self._resources
        if resources is not None:
            if resources.packaged:
                missing = resources.missing_paddle_model_directories()
                if missing:
                    raise CapabilityUnavailable(
                        "ocr",
                        "Bundled OCR model directories are incomplete: "
                        + ", ".join(missing),
                    )
            model_directories = resources.paddle_model_directories(model)
            if model_directories.complete:
                return model_directories
            if not self._allow_legacy_model_names:
                raise CapabilityUnavailable(
                    "ocr",
                    "Bundled OCR model directories are incomplete: "
                    + ", ".join(model_directories.missing_directory_names()),
                )
        if self._allow_legacy_model_names:
            return None
        raise CapabilityUnavailable(
            "ocr",
            "Bundled OCR model directories are required; development downloads "
            "require explicit legacy opt-in.",
        )


def _prepared_image_array(image: PreparedOcrImage) -> np.ndarray[Any, np.dtype[np.uint8]]:
    rows = np.frombuffer(image.data, dtype=np.uint8).reshape(image.height, image.stride)
    if image.pixel_format is OcrPixelFormat.GRAY8:
        # The real PP-OCRv6 document pipeline expects HWC input even when the
        # preprocessing choice is grayscale.  Passing a two-dimensional array
        # reaches a later Paddle operator with the wrong rank, so retain the
        # grayscale values while expanding them to three equal channels here.
        gray = rows[:, : image.width]
        pixels = np.repeat(gray[:, :, np.newaxis], 3, axis=2)
    elif image.pixel_format is OcrPixelFormat.BGR8:
        pixels = rows[:, : image.width * 3].reshape(image.height, image.width, 3)
    else:  # pragma: no cover - PreparedOcrImage already enforces the enum
        raise OcrError(f"Unsupported OCR pixel format: {image.pixel_format}")
    return np.ascontiguousarray(pixels)


def _materialize_result_items(raw_result: object) -> tuple[object, ...]:
    if isinstance(raw_result, Mapping) or hasattr(raw_result, "json"):
        return (raw_result,)
    if isinstance(raw_result, (str, bytes)) or not isinstance(raw_result, Iterable):
        raise OcrError("PaddleOCR predict() returned a non-iterable result.")
    return tuple(raw_result)


def _result_payload(item: object) -> Mapping[str, object]:
    payload: object
    if isinstance(item, Mapping):
        payload = item
    else:
        payload = getattr(item, "json", None)
        if callable(payload):
            payload = payload()
    if not isinstance(payload, Mapping):
        raise OcrError("PaddleOCR result must expose a JSON mapping.")
    inner = payload.get("res", payload)
    if not isinstance(inner, Mapping):
        raise OcrError("PaddleOCR result 'res' must be a mapping.")
    return inner


def _as_sequence(value: object, field_name: str) -> list[object]:
    if isinstance(value, np.ndarray):
        return list(value)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(value)
    raise OcrError(f"PaddleOCR {field_name} must be an array.")


def _parse_paddle_results(items: tuple[object, ...]) -> tuple[OcrLine, ...]:
    lines: list[OcrLine] = []
    for result_index, item in enumerate(items):
        payload = _result_payload(item)
        missing = [
            name for name in ("rec_texts", "rec_scores") if name not in payload
        ]
        if missing:
            raise OcrError(
                f"PaddleOCR result {result_index} is missing: {', '.join(missing)}."
            )
        boxes_field = "rec_polys"
        boxes_value = payload.get(boxes_field)
        if boxes_value is None:
            boxes_field = "rec_boxes"
            boxes_value = payload.get(boxes_field)
        if boxes_value is None:
            raise OcrError(
                f"PaddleOCR result {result_index} is missing rec_polys/rec_boxes."
            )
        texts = _as_sequence(payload["rec_texts"], "rec_texts")
        scores = _as_sequence(payload["rec_scores"], "rec_scores")
        boxes = _as_sequence(boxes_value, "rec_polys/rec_boxes")
        if not (len(texts) == len(scores) == len(boxes)):
            raise OcrError(
                "PaddleOCR box/text/score lengths differ: "
                f"boxes={len(boxes)}, texts={len(texts)}, scores={len(scores)}."
            )
        for line_index, (text, score, box) in enumerate(
            zip(texts, scores, boxes, strict=True)
        ):
            if not isinstance(text, str):
                raise OcrError(
                    f"PaddleOCR result {result_index} line {line_index} text is not a string."
                )
            if not text.strip():
                continue
            if isinstance(score, bool) or not isinstance(score, Real):
                raise OcrError(
                    f"PaddleOCR result {result_index} line {line_index} score is invalid."
                )
            try:
                bounds = _box_bounds(box, boxes_field)
                line = OcrLine(text=text, confidence=float(score), bounds=bounds)
            except (TypeError, ValueError) as error:
                raise OcrError(
                    f"PaddleOCR result {result_index} line {line_index} is invalid."
                ) from error
            lines.append(line)
    return tuple(lines)


def _box_bounds(box: object, field_name: str) -> OcrBounds:
    try:
        coordinates = np.asarray(box, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise OcrError("PaddleOCR box contains non-numeric coordinates.") from error
    if field_name == "rec_boxes" and coordinates.shape == (4,):
        left, top, right, bottom = coordinates.tolist()
    elif field_name == "rec_polys" and coordinates.shape == (4, 2):
        left = float(coordinates[:, 0].min())
        top = float(coordinates[:, 1].min())
        right = float(coordinates[:, 0].max())
        bottom = float(coordinates[:, 1].max())
    else:
        raise OcrError(
            "PaddleOCR rec_boxes must be shape (4,), and rec_polys must be shape (4, 2)."
        )
    return OcrBounds(left=left, top=top, right=right, bottom=bottom)
