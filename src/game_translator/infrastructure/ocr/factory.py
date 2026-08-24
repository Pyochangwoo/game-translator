from __future__ import annotations

from collections.abc import Callable

from game_translator.application.ports.ocr import OcrProvider
from game_translator.domain.models import Availability
from game_translator.infrastructure.ocr.fallback import UnavailableOcrProvider
from game_translator.infrastructure.ocr.paddle import PaddleOcrProvider
from game_translator.infrastructure.packaging.resources import InstallResourceLocator

ProviderFactory = Callable[[], OcrProvider]


def create_ocr_provider(
    availability: Availability,
    *,
    resources: InstallResourceLocator | None = None,
    allow_legacy_model_names: bool = False,
    provider_factory: ProviderFactory | None = None,
) -> OcrProvider:
    if not isinstance(availability, Availability):
        raise TypeError("availability must be Availability.")
    if resources is not None and not isinstance(resources, InstallResourceLocator):
        raise TypeError("resources must be InstallResourceLocator or None.")
    if not isinstance(allow_legacy_model_names, bool):
        raise TypeError("allow_legacy_model_names must be a boolean.")
    if provider_factory is not None and not callable(provider_factory):
        raise TypeError("provider_factory must be callable or None.")
    resolved_resources = resources or InstallResourceLocator.discover()
    if resolved_resources.packaged and allow_legacy_model_names:
        raise ValueError(
            "Packaged OCR cannot enable legacy model-name download fallback."
        )
    if availability.available:
        try:
            if provider_factory is not None:
                return provider_factory()
            return PaddleOcrProvider(
                resources=resolved_resources,
                allow_legacy_model_names=allow_legacy_model_names,
            )
        except Exception as error:
            return UnavailableOcrProvider(
                "Failed to initialize the PaddleOCR adapter: "
                f"{type(error).__name__}."
            )
    return UnavailableOcrProvider(
        availability.reason or "PaddleOCR runtime is unavailable."
    )
