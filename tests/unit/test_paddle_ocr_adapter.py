from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.ocr import (
    OcrError,
    OcrModelVariant,
    OcrPixelFormat,
    PreparedOcrImage,
)
from game_translator.infrastructure.ocr.paddle import (
    PADDLE_MODEL_NAMES,
    PaddleOcrProvider,
)
from game_translator.infrastructure.packaging.resources import (
    PADDLE_MODEL_RUNTIME_FILE_NAMES,
    InstallResourceLocator,
)


def _write_model_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES:
        (path / file_name).write_bytes(b"runtime")


def _image(
    *,
    pixel_format: OcrPixelFormat = OcrPixelFormat.BGR8,
    width: int = 2,
    height: int = 1,
    stride: int = 8,
    data: bytes = bytes((1, 2, 3, 4, 5, 6, 99, 98)),
) -> PreparedOcrImage:
    return PreparedOcrImage(
        width=width,
        height=height,
        stride=stride,
        data=data,
        pixel_format=pixel_format,
        preprocess_ms=1,
    )


def _payload(
    *,
    texts: object = ("right", "left", ""),
    scores: object = np.array((0.8, 0.9, 0.1), dtype=np.float32),
    boxes: object = np.array(
        (
            ((50, 10), (80, 10), (80, 30), (50, 30)),
            ((0, 10), (40, 10), (40, 30), (0, 30)),
            ((0, 40), (10, 40), (10, 50), (0, 50)),
        ),
        dtype=np.int16,
    ),
) -> dict[str, object]:
    return {"res": {"rec_texts": texts, "rec_scores": scores, "rec_polys": boxes}}


class JsonResult:
    def __init__(self, payload: dict[str, object]) -> None:
        self.json = payload


class FakeEngine:
    def __init__(self, result: object) -> None:
        self.result = result
        self.inputs: list[np.ndarray] = []

    def predict(self, *, input: np.ndarray) -> object:
        self.inputs.append(input)
        return self.result


def test_adapter_loads_lazily_caches_by_model_and_parses_v3_json() -> None:
    engines: dict[OcrModelVariant, FakeEngine] = {}
    factory_calls: list[OcrModelVariant] = []

    def factory(model: OcrModelVariant) -> FakeEngine:
        factory_calls.append(model)
        engine = FakeEngine([JsonResult(_payload())])
        engines[model] = engine
        return engine

    ticks = iter((0, 5_000_000, 10_000_000, 14_000_000, 20_000_000, 23_000_000))
    provider = PaddleOcrProvider(
        engine_factory=factory,
        perf_counter_ns=ticks.__next__,
    )

    assert provider.is_loaded(OcrModelVariant.SMALL) is False
    cold = provider.recognize(_image(), OcrModelVariant.SMALL)
    warm = provider.recognize(_image(), OcrModelVariant.SMALL)

    assert factory_calls == [OcrModelVariant.SMALL]
    assert provider.is_loaded(OcrModelVariant.SMALL) is True
    assert [line.text for line in cold.lines] == ["right", "left"]
    assert cold.lines[0].confidence == pytest.approx(0.8)
    assert (cold.model_load_ms, cold.ocr_ms) == (5.0, 4.0)
    assert (warm.model_load_ms, warm.ocr_ms) == (0.0, 3.0)
    captured = engines[OcrModelVariant.SMALL].inputs[0]
    assert captured.shape == (1, 2, 3)
    assert captured.flags.c_contiguous
    assert captured.tobytes() == bytes((1, 2, 3, 4, 5, 6))


def test_default_factory_pins_official_small_and_tiny_model_pairs() -> None:
    created: list[tuple[dict[str, object], FakeEngine]] = []

    def engine_class(**kwargs: object) -> FakeEngine:
        engine = FakeEngine([_payload(texts=(), scores=(), boxes=())])
        created.append((kwargs, engine))
        return engine

    module = SimpleNamespace(PaddleOCR=engine_class)
    ticks = iter((0, 0, 0, 0, 0, 0, 0, 0))
    provider = PaddleOcrProvider(
        module_importer=lambda name: module,
        engine_options={"device": "gpu:0", "text_rec_score_thresh": 0.9},
        allow_legacy_model_names=True,
        perf_counter_ns=ticks.__next__,
    )

    provider.recognize(_image(), OcrModelVariant.SMALL)
    provider.recognize(_image(), OcrModelVariant.TINY)

    assert len(created) == 2
    for model, (kwargs, _) in zip(OcrModelVariant, created, strict=True):
        detection, recognition = PADDLE_MODEL_NAMES[model]
        assert kwargs["text_detection_model_name"] == detection
        assert kwargs["text_recognition_model_name"] == recognition
        assert kwargs["text_rec_score_thresh"] == 0.0
        assert kwargs["engine"] == "paddle_static"
        assert kwargs["device"] == "gpu:0"
        assert kwargs["enable_mkldnn"] is False
        assert kwargs["use_doc_orientation_classify"] is False
        assert kwargs["use_doc_unwarping"] is False
        assert kwargs["use_textline_orientation"] is False


def test_default_factory_passes_explicit_packaged_model_directories(
    tmp_path: Path,
) -> None:
    resources = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )
    for model in OcrModelVariant:
        directories = resources.paddle_model_directories(model)
        _write_model_directory(directories.detection)
        _write_model_directory(directories.recognition)
    created: list[dict[str, object]] = []

    def engine_class(**kwargs: object) -> FakeEngine:
        created.append(kwargs)
        return FakeEngine([_payload(texts=(), scores=(), boxes=())])

    provider = PaddleOcrProvider(
        module_importer=lambda name: SimpleNamespace(PaddleOCR=engine_class),
        resources=resources,
        engine_options={
            "text_detection_model_dir": "ignored-detection",
            "text_recognition_model_dir": "ignored-recognition",
        },
        perf_counter_ns=iter((0, 0, 0, 0)).__next__,
    )

    provider.recognize(_image(), OcrModelVariant.SMALL)

    directories = resources.paddle_model_directories(OcrModelVariant.SMALL)
    assert created[0]["text_detection_model_dir"] == str(directories.detection)
    assert created[0]["text_recognition_model_dir"] == str(directories.recognition)


def test_packaged_provider_rejects_missing_models_without_import_or_fallback(
    tmp_path: Path,
) -> None:
    imported: list[str] = []
    resources = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )

    with pytest.raises(CapabilityUnavailable, match="directories are incomplete"):
        PaddleOcrProvider(
            module_importer=lambda name: imported.append(name),  # type: ignore[arg-type]
            resources=resources,
        )

    assert imported == []


def test_packaged_provider_cannot_enable_legacy_model_name_fallback(
    tmp_path: Path,
) -> None:
    resources = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )

    with pytest.raises(ValueError, match="cannot enable"):
        PaddleOcrProvider(
            resources=resources,
            allow_legacy_model_names=True,
        )


@pytest.mark.parametrize(
    ("texts", "scores", "boxes"),
    [
        (("one",), (0.9, 0.8), (((0, 0), (1, 0), (1, 1), (0, 1)),)),
        (("one", "two"), (0.9,), (((0, 0), (1, 0), (1, 1), (0, 1)),)),
        (("one",), (0.9,), ()),
    ],
)
def test_adapter_fails_closed_when_box_text_score_lengths_differ(
    texts: object,
    scores: object,
    boxes: object,
) -> None:
    engine = FakeEngine([_payload(texts=texts, scores=scores, boxes=boxes)])
    provider = PaddleOcrProvider(
        engine_factory=lambda model: engine,
        perf_counter_ns=iter((0, 0, 0)).__next__,
    )

    with pytest.raises(OcrError, match="lengths differ"):
        provider.recognize(_image(), OcrModelVariant.SMALL)


@pytest.mark.parametrize(
    "payload",
    [
        {"res": {"rec_scores": (0.9,), "rec_polys": ((0, 0, 1, 1),)}},
        {"res": {"rec_texts": ("one",), "rec_polys": ((0, 0, 1, 1),)}},
        _payload(texts=(1,), scores=(0.9,), boxes=((0, 0, 1, 1),)),
        _payload(texts=("one",), scores=("0.9",), boxes=((0, 0, 1, 1),)),
        _payload(texts=("one",), scores=(0.9,), boxes=((0, 0, 1),)),
    ],
)
def test_adapter_rejects_malformed_v3_payload(payload: dict[str, object]) -> None:
    provider = PaddleOcrProvider(
        engine_factory=lambda model: FakeEngine([payload]),
        perf_counter_ns=iter((0, 0, 0)).__next__,
    )

    with pytest.raises(OcrError):
        provider.recognize(_image(), OcrModelVariant.SMALL)


def test_missing_default_runtime_is_reported_as_capability_unavailable() -> None:
    def missing(name: str) -> object:
        raise ModuleNotFoundError(name)

    provider = PaddleOcrProvider(
        module_importer=missing,
        allow_legacy_model_names=True,
        perf_counter_ns=iter((0, 0)).__next__,
    )

    with pytest.raises(CapabilityUnavailable, match=r"PaddleOCR 3\.7"):
        provider.recognize(_image(), OcrModelVariant.SMALL)


def test_adapter_expands_gray_image_to_the_three_channel_paddle_contract() -> None:
    engine = FakeEngine([_payload(texts=(), scores=(), boxes=())])
    provider = PaddleOcrProvider(
        engine_factory=lambda model: engine,
        perf_counter_ns=iter((0, 0, 0, 0)).__next__,
    )
    image = _image(
        pixel_format=OcrPixelFormat.GRAY8,
        width=2,
        height=1,
        stride=3,
        data=bytes((10, 20, 99)),
    )

    provider.recognize(image, OcrModelVariant.SMALL)

    assert engine.inputs[0].shape == (1, 2, 3)
    assert engine.inputs[0].tolist() == [
        [[10, 10, 10], [20, 20, 20]],
    ]
