from __future__ import annotations

import sys

from game_translator.application.ports.capture import CaptureProvider
from game_translator.application.ports.hotkey import GlobalHotkeyRegistrar
from game_translator.application.ports.window_catalog import WindowCatalog
from game_translator.domain.models import CapabilityReport
from game_translator.infrastructure.capture import (
    UnavailableCaptureProvider,
    WindowsGdiCaptureProvider,
)
from game_translator.infrastructure.native.fallback import UnavailableWindowCatalog
from game_translator.infrastructure.native.hotkey_fallback import (
    UnavailableGlobalHotkeyRegistrar,
)
from game_translator.infrastructure.native.windows import (
    WindowsGlobalHotkeyRegistrar,
    WindowsWindowCatalog,
)


def create_window_catalog(capabilities: CapabilityReport) -> WindowCatalog:
    if sys.platform == "win32" and capabilities.window_detection.available:
        return WindowsWindowCatalog()
    return UnavailableWindowCatalog(
        capabilities.window_detection.reason or "Windows 창 탐색 기능을 사용할 수 없습니다."
    )


def create_capture_provider(capabilities: CapabilityReport) -> CaptureProvider:
    if sys.platform == "win32" and capabilities.capture.available:
        try:
            return WindowsGdiCaptureProvider()
        except Exception as error:
            return UnavailableCaptureProvider(
                "Windows 화면 캡처 모듈을 초기화하지 못했습니다: "
                f"{type(error).__name__}"
            )
    return UnavailableCaptureProvider(
        capabilities.capture.reason or "Windows 화면 캡처 기능을 사용할 수 없습니다."
    )


def create_global_hotkey_registrar(
    capabilities: CapabilityReport,
) -> GlobalHotkeyRegistrar:
    if sys.platform == "win32" and capabilities.global_hotkeys.available:
        return WindowsGlobalHotkeyRegistrar()
    return UnavailableGlobalHotkeyRegistrar(
        capabilities.global_hotkeys.reason
        or "Windows 전역 단축키 기능을 사용할 수 없습니다."
    )
