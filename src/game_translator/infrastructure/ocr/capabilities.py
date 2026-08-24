from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Callable
from types import ModuleType

from game_translator.domain.models import Availability, CapabilityState
from game_translator.infrastructure.packaging.resources import InstallResourceLocator

ModuleFinder = Callable[[str], object | None]
ModuleImporter = Callable[[str], ModuleType | object]


class PaddleOcrCapabilities:
    """Probe the optional PaddleOCR runtime without loading any model."""

    def __init__(
        self,
        *,
        module_finder: ModuleFinder = importlib.util.find_spec,
        module_importer: ModuleImporter = importlib.import_module,
        resources: InstallResourceLocator | None = None,
        allow_legacy_model_names: bool = False,
    ) -> None:
        if not callable(module_finder):
            raise TypeError("module_finder must be callable.")
        if not callable(module_importer):
            raise TypeError("module_importer must be callable.")
        if resources is not None and not isinstance(resources, InstallResourceLocator):
            raise TypeError("resources must be InstallResourceLocator or None.")
        if not isinstance(allow_legacy_model_names, bool):
            raise TypeError("allow_legacy_model_names must be a boolean.")
        resolved_resources = resources or InstallResourceLocator.discover()
        if resolved_resources.packaged and allow_legacy_model_names:
            raise ValueError(
                "Packaged OCR cannot enable legacy model-name download fallback."
            )
        self._module_finder = module_finder
        self._module_importer = module_importer
        self._resources = resolved_resources
        self._allow_legacy_model_names = allow_legacy_model_names

    def inspect(self) -> Availability:
        missing_resources = self._resources.missing_paddle_model_directories()
        if missing_resources and not self._allow_legacy_model_names:
            return Availability(
                CapabilityState.UNAVAILABLE,
                "Bundled OCR model directories are incomplete: "
                + ", ".join(missing_resources),
            )
        module_names = ("paddle", "paddleocr")
        try:
            missing = [name for name in module_names if self._module_finder(name) is None]
        except (ImportError, ModuleNotFoundError, ValueError) as error:
            return Availability(
                CapabilityState.UNAVAILABLE,
                f"Failed to inspect PaddleOCR modules ({type(error).__name__}).",
            )
        if missing:
            return Availability(
                CapabilityState.UNAVAILABLE,
                "Missing OCR runtime modules: " + ", ".join(missing),
            )
        for module_name in module_names:
            try:
                module = self._module_importer(module_name)
            except Exception as error:
                return Availability(
                    CapabilityState.UNAVAILABLE,
                    f"Failed to import {module_name} ({type(error).__name__}).",
                )
            if module_name == "paddleocr" and not callable(
                getattr(module, "PaddleOCR", None)
            ):
                return Availability(
                    CapabilityState.UNAVAILABLE,
                    "The paddleocr module does not expose PaddleOCR.",
                )
        return Availability(CapabilityState.AVAILABLE)
