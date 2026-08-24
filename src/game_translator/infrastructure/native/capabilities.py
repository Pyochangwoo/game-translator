from __future__ import annotations

import importlib
import importlib.util
import sys

from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
)


def _available() -> Availability:
    return Availability(CapabilityState.AVAILABLE)


def _unavailable(reason: str) -> Availability:
    return Availability(CapabilityState.UNAVAILABLE, reason)


def _probe_modules(module_names: tuple[str, ...], feature_name: str) -> Availability:
    missing = tuple(
        module_name
        for module_name in module_names
        if importlib.util.find_spec(module_name) is None
    )
    if missing:
        return _unavailable(
            f"pywin32 {feature_name} 모듈을 찾을 수 없습니다: " + ", ".join(missing)
        )
    for module_name in module_names:
        try:
            importlib.import_module(module_name)
        except Exception as error:
            return _unavailable(
                f"pywin32 {feature_name} 모듈을 초기화하지 못했습니다: "
                f"{module_name} ({type(error).__name__})"
            )
    return _available()


class SystemNativeCapabilities:
    def inspect(self) -> CapabilityReport:
        if sys.platform != "win32":
            reason = "Windows 데스크톱 세션에서만 사용할 수 있습니다."
            unavailable = _unavailable(reason)
            return CapabilityReport(unavailable, unavailable, unavailable, unavailable)

        native = _probe_modules(("win32gui", "win32process"), "창 탐색")
        capture = _probe_modules(("win32gui", "win32ui", "win32con"), "캡처")
        return CapabilityReport(
            window_detection=native,
            capture=capture,
            global_hotkeys=_available(),
            system_tray=_available(),
        )
