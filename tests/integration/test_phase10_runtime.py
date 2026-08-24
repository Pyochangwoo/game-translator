import threading
from typing import ClassVar

import game_translator.bootstrap.application as application_module
from game_translator.bootstrap.application import build_runtime
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
)
from game_translator.infrastructure.config import AppPaths


class FakeSelectorInputSource:
    instances: ClassVar[list["FakeSelectorInputSource"]] = []
    lifecycle: ClassVar[list[str]] = []

    def __init__(self) -> None:
        self.start_threads: list[int] = []
        self.close_threads: list[int] = []
        self.handler = None
        self.closed = False
        type(self).instances.append(self)

    def start(self) -> None:
        self.start_threads.append(threading.get_ident())
        type(self).lifecycle.append("selector-start")

    def activate(self, handler) -> None:
        self.handler = handler

    def deactivate(self) -> None:
        self.handler = None

    def close(self) -> None:
        self.close_threads.append(threading.get_ident())
        self.closed = True
        self.handler = None
        type(self).lifecycle.append("selector-close")


class FakeStyleAdapter:
    def apply(self, _window_id: int, *, click_through: bool) -> None:
        assert isinstance(click_through, bool)

    def show_no_activate(self, _window_id: int) -> None:
        return None


def test_runtime_starts_and_closes_selector_input_off_qt_after_presenter(
    tmp_path,
    monkeypatch,
) -> None:
    unavailable = Availability(CapabilityState.UNAVAILABLE, "test unavailable")
    capabilities = CapabilityReport(
        window_detection=unavailable,
        capture=unavailable,
        global_hotkeys=unavailable,
        system_tray=unavailable,
    )
    FakeSelectorInputSource.instances.clear()
    FakeSelectorInputSource.lifecycle.clear()
    original_presenter_close = application_module.MainPresenter.close

    def observe_presenter_close(self) -> bool:
        FakeSelectorInputSource.lifecycle.append("presenter-close")
        return original_presenter_close(self)

    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsRegionSelectorInputSource",
        FakeSelectorInputSource,
    )
    monkeypatch.setattr(
        application_module.MainPresenter,
        "close",
        observe_presenter_close,
    )
    monkeypatch.setattr(
        application_module.TrayController,
        "start",
        lambda _self: False,
    )
    monkeypatch.setattr(application_module.sys, "platform", "win32")

    runtime = build_runtime(AppPaths.from_root(tmp_path / "phase10-runtime"))
    source = FakeSelectorInputSource.instances[0]
    assert runtime.selector_input is source
    assert source.start_threads
    assert source.start_threads[0] != threading.get_ident()

    runtime.close()
    runtime.close()

    assert source.closed
    assert len(source.close_threads) == 1
    assert source.close_threads[0] != threading.get_ident()
    assert FakeSelectorInputSource.lifecycle.index(
        "presenter-close"
    ) < FakeSelectorInputSource.lifecycle.index("selector-close")


def test_runtime_falls_back_when_selector_input_cannot_start(
    tmp_path,
    monkeypatch,
) -> None:
    class FailingSelectorInputSource(FakeSelectorInputSource):
        def start(self) -> None:
            self.start_threads.append(threading.get_ident())
            raise OSError("injected selector startup failure")

    unavailable = Availability(CapabilityState.UNAVAILABLE, "test unavailable")
    capabilities = CapabilityReport(
        window_detection=unavailable,
        capture=unavailable,
        global_hotkeys=unavailable,
        system_tray=unavailable,
    )
    FakeSelectorInputSource.instances.clear()
    FakeSelectorInputSource.lifecycle.clear()
    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsRegionSelectorInputSource",
        FailingSelectorInputSource,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsOverlayStyleAdapter",
        FakeStyleAdapter,
    )
    monkeypatch.setattr(
        application_module.TrayController,
        "start",
        lambda _self: False,
    )
    monkeypatch.setattr(application_module.sys, "platform", "win32")

    runtime = build_runtime(AppPaths.from_root(tmp_path / "phase10-fallback"))
    source = FakeSelectorInputSource.instances[0]
    try:
        assert runtime.selector_input is None
        assert runtime.presenter._region_selector_controller is None
        assert source.start_threads[0] != threading.get_ident()
        assert source.closed
        assert source.close_threads[0] != threading.get_ident()
    finally:
        runtime.close()


def test_runtime_does_not_start_selector_without_safe_native_style(
    tmp_path,
    monkeypatch,
) -> None:
    unavailable = Availability(CapabilityState.UNAVAILABLE, "test unavailable")
    capabilities = CapabilityReport(
        window_detection=unavailable,
        capture=unavailable,
        global_hotkeys=unavailable,
        system_tray=unavailable,
    )

    def fail_style_adapter() -> None:
        raise OSError("injected style failure")

    FakeSelectorInputSource.instances.clear()
    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsRegionSelectorInputSource",
        FakeSelectorInputSource,
    )
    monkeypatch.setattr(
        application_module,
        "WindowsOverlayStyleAdapter",
        fail_style_adapter,
    )
    monkeypatch.setattr(
        application_module.TrayController,
        "start",
        lambda _self: False,
    )
    monkeypatch.setattr(application_module.sys, "platform", "win32")

    runtime = build_runtime(AppPaths.from_root(tmp_path / "phase10-style-fallback"))
    try:
        assert runtime.selector_input is None
        assert FakeSelectorInputSource.instances == []
        assert not runtime.presenter._auxiliary_overlays_available
    finally:
        runtime.close()
