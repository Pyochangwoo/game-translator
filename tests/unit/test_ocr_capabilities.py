from pathlib import Path
from types import SimpleNamespace

import pytest

from game_translator.application.ports.ocr import OcrProvider
from game_translator.domain.errors import CapabilityUnavailable
from game_translator.domain.models import Availability, CapabilityState
from game_translator.domain.ocr import OcrModelVariant, OcrPixelFormat, PreparedOcrImage
from game_translator.infrastructure.ocr.capabilities import PaddleOcrCapabilities
from game_translator.infrastructure.ocr.factory import create_ocr_provider
from game_translator.infrastructure.ocr.fallback import UnavailableOcrProvider
from game_translator.infrastructure.ocr.paddle import PaddleOcrProvider
from game_translator.infrastructure.packaging.resources import (
    PADDLE_MODEL_RUNTIME_FILE_NAMES,
    InstallResourceLocator,
)


def _write_model_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES:
        (path / file_name).write_bytes(b"runtime")


def _image() -> PreparedOcrImage:
    return PreparedOcrImage(
        width=1,
        height=1,
        stride=1,
        data=b"\0",
        pixel_format=OcrPixelFormat.GRAY8,
        preprocess_ms=0,
    )


def _resources(tmp_path: Path, *, complete: bool) -> InstallResourceLocator:
    resources = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )
    if complete:
        for model in OcrModelVariant:
            directories = resources.paddle_model_directories(model)
            _write_model_directory(directories.detection)
            _write_model_directory(directories.recognition)
    return resources


def test_capability_reports_missing_runtime_without_importing() -> None:
    imported: list[str] = []
    capability = PaddleOcrCapabilities(
        module_finder=lambda name: None if name == "paddleocr" else object(),
        module_importer=lambda name: imported.append(name),  # type: ignore[arg-type]
        allow_legacy_model_names=True,
    ).inspect()

    assert capability.state is CapabilityState.UNAVAILABLE
    assert "paddleocr" in capability.reason
    assert imported == []


def test_capability_rejects_broken_import_or_incomplete_module() -> None:
    def broken_import(name: str) -> object:
        if name == "paddleocr":
            raise RuntimeError("broken DLL")
        return object()

    broken = PaddleOcrCapabilities(
        module_finder=lambda name: object(),
        module_importer=broken_import,
        allow_legacy_model_names=True,
    ).inspect()
    incomplete = PaddleOcrCapabilities(
        module_finder=lambda name: object(),
        module_importer=lambda name: object(),
        allow_legacy_model_names=True,
    ).inspect()

    assert broken.state is CapabilityState.UNAVAILABLE
    assert "RuntimeError" in broken.reason
    assert incomplete.state is CapabilityState.UNAVAILABLE
    assert "does not expose" in incomplete.reason


def test_capability_reports_available_only_after_both_modules_import() -> None:
    imported: list[str] = []

    def importer(name: str) -> object:
        imported.append(name)
        return SimpleNamespace(PaddleOCR=lambda: None) if name == "paddleocr" else object()

    result = PaddleOcrCapabilities(
        module_finder=lambda name: object(),
        module_importer=importer,
        allow_legacy_model_names=True,
    ).inspect()

    assert result.available is True
    assert imported == ["paddle", "paddleocr"]


def test_packaged_capability_fails_before_import_when_model_pack_is_missing(
    tmp_path: Path,
) -> None:
    imported: list[str] = []

    result = PaddleOcrCapabilities(
        module_finder=lambda name: object(),
        module_importer=lambda name: imported.append(name),  # type: ignore[arg-type]
        resources=_resources(tmp_path, complete=False),
    ).inspect()

    assert result.state is CapabilityState.UNAVAILABLE
    assert "directories are incomplete" in result.reason
    assert "PP-OCRv6_small_det" in result.reason
    assert imported == []


def test_packaged_capability_accepts_complete_local_model_pack(tmp_path: Path) -> None:
    def importer(name: str) -> object:
        return SimpleNamespace(PaddleOCR=lambda: None) if name == "paddleocr" else object()

    result = PaddleOcrCapabilities(
        module_finder=lambda name: object(),
        module_importer=importer,
        resources=_resources(tmp_path, complete=True),
    ).inspect()

    assert result.available is True


def test_packaged_capability_rejects_legacy_download_opt_in(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot enable"):
        PaddleOcrCapabilities(
            resources=_resources(tmp_path, complete=False),
            allow_legacy_model_names=True,
        )


def test_factory_returns_fallback_for_unavailable_or_failed_adapter() -> None:
    unavailable = Availability(CapabilityState.UNAVAILABLE, "not installed")
    fallback: OcrProvider = create_ocr_provider(unavailable)
    failed = create_ocr_provider(
        Availability(CapabilityState.AVAILABLE),
        provider_factory=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    assert isinstance(fallback, UnavailableOcrProvider)
    assert isinstance(failed, UnavailableOcrProvider)
    with pytest.raises(CapabilityUnavailable, match="not installed"):
        fallback.recognize(_image(), OcrModelVariant.SMALL)
    with pytest.raises(CapabilityUnavailable, match="RuntimeError"):
        failed.recognize(_image(), OcrModelVariant.SMALL)


def test_factory_builds_explicit_directory_provider_or_fails_closed(
    tmp_path: Path,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    complete = create_ocr_provider(
        available,
        resources=_resources(tmp_path / "complete", complete=True),
    )
    missing = create_ocr_provider(
        available,
        resources=_resources(tmp_path / "missing", complete=False),
    )

    assert isinstance(complete, PaddleOcrProvider)
    assert isinstance(missing, UnavailableOcrProvider)
    with pytest.raises(CapabilityUnavailable, match="CapabilityUnavailable"):
        missing.recognize(_image(), OcrModelVariant.SMALL)
