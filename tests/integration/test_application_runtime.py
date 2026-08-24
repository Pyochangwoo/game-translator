import subprocess
import sys
import threading
from dataclasses import replace
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QSystemTrayIcon
from shiboken6 import isValid

import game_translator.bootstrap.application as application_module
from game_translator.application.use_cases import (
    AiConnectionProbeResult,
    AiConnectionProbeStatus,
    ManageGameProfiles,
)
from game_translator.bootstrap.application import build_runtime
from game_translator.domain.context import ContextSettings
from game_translator.domain.hotkey import HotkeyAction, HotkeyInvocation
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    CapturedFrame,
    GameWindow,
    NormalizedRect,
)
from game_translator.domain.ocr import (
    OcrBounds,
    OcrLine,
    OcrModelVariant,
    OcrPixelFormat,
    OcrPreprocessOptions,
    OcrProviderResult,
    OcrRecognitionOptions,
)
from game_translator.domain.translation import TextDelta
from game_translator.infrastructure.config import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
    AiProviderMode,
    AiSettings,
    AppPaths,
    AppSettings,
    JsonSettingsStore,
)
from game_translator.infrastructure.native import SystemNativeCapabilities
from game_translator.infrastructure.packaging.manifest import ReleaseManifestError
from game_translator.infrastructure.packaging.resources import InstallResourceLocator
from game_translator.infrastructure.persistence import (
    FileProfilePreviewStore,
    SqlAlchemyContextSettingsRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    initialize_database,
)
from game_translator.presentation.qt import MainWindow, TrayController
from game_translator.presentation.qt.main_presenter import MainPresenter


def test_runtime_retains_presenter_and_releases_resources(
    tmp_path,
    qapp,
    monkeypatch,
) -> None:
    runtime = build_runtime(AppPaths.from_root(tmp_path / "runtime"))
    window = runtime.window
    assert isinstance(runtime.presenter, MainPresenter)
    assert runtime.app is qapp
    assert not runtime.owns_application

    quit_calls: list[bool] = []
    monkeypatch.setattr(qapp, "quit", lambda: quit_calls.append(True))
    window.show()
    qapp.processEvents()
    assert window.isVisible()

    runtime.close()
    runtime.close()

    assert not quit_calls
    assert not isValid(window)
    log_path = tmp_path / "runtime" / "logs" / "game-translator.log"
    log_path.replace(log_path.with_name("released.log"))


def test_runtime_wires_platform_capture_into_async_preview(
    tmp_path,
    qapp,
    qtbot,
    monkeypatch,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    candidate = GameWindow(
        window_id=121,
        process_id=51,
        process_name="Game.exe",
        window_class="Game Window",
        title="Runtime Capture",
        client_x=0,
        client_y=0,
        client_width=320,
        client_height=180,
        minimized=False,
    )

    class RuntimeCatalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            return (candidate,)

    class RuntimeCaptureProvider:
        def __init__(self) -> None:
            self.thread_ids: list[int] = []

        def capture_client(self, window: GameWindow) -> CapturedFrame:
            self.thread_ids.append(threading.get_ident())
            return CapturedFrame(
                width=2,
                height=2,
                stride=8,
                data=b"\x10\x20\x30\xff" * 4,
                capture_ms=1.5,
            )

    provider = RuntimeCaptureProvider()
    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "create_window_catalog",
        lambda _capabilities: RuntimeCatalog(),
    )
    monkeypatch.setattr(
        application_module,
        "create_capture_provider",
        lambda _capabilities: provider,
    )

    runtime = build_runtime(AppPaths.from_root(tmp_path / "capture-runtime"))
    try:
        runtime.presenter.refresh_game_windows()
        qtbot.waitUntil(lambda: runtime.window.window_selector.count() == 1)
        runtime.presenter.connect_selected_game()
        runtime.presenter.capture_connected_game()
        qtbot.waitUntil(
            lambda: "캡처 완료" in runtime.window.capture_status_label.text()
        )

        assert provider.thread_ids
        assert provider.thread_ids[0] != threading.get_ident()
        assert runtime.window.capture_preview_label.pixmap() is not None
    finally:
        runtime.close()


def test_runtime_loads_saves_and_probes_external_ai_off_ui_thread(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "ai-runtime")
    paths.ensure()
    settings_store = JsonSettingsStore(paths.config / "settings.json")
    initial_ai = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
        model="initial-wsl-model",
        timeout_seconds=5.0,
    )
    settings_store.save(AppSettings(minimize_to_tray=False, ai=initial_ai))
    observed: list[tuple[AiSettings, int, bool]] = []

    def probe_external_ai(
        settings: AiSettings,
        is_cancelled,
    ) -> AiConnectionProbeResult:
        observed.append((settings, threading.get_ident(), is_cancelled()))
        return AiConnectionProbeResult(
            status=AiConnectionProbeStatus.SUCCESS,
            transport_succeeded=True,
            first_delta_ms=25.0,
            stream_ms=70.0,
            validation_ms=1.5,
            total_ms=72.0,
            plain_validation_succeeded=True,
            delta_count=2,
        )

    monkeypatch.setattr(
        application_module,
        "_probe_external_ai",
        probe_external_ai,
    )
    runtime = build_runtime(paths)
    try:
        runtime.window.settings_button.click()
        dialog = runtime.window.ai_settings_dialog
        qtbot.waitUntil(dialog.isVisible)
        assert dialog.model_edit.text() == "initial-wsl-model"
        assert dialog.url_edit.text().endswith("/v1/chat/completions")

        dialog.model_edit.setText("updated-wsl-model")
        dialog.timeout_spin.setValue(18.5)
        dialog.save_button.click()
        qtbot.waitUntil(lambda: "저장했습니다" in dialog.status_label.text())

        saved = settings_store.load()
        assert saved.ai.model == "updated-wsl-model"
        assert saved.ai.timeout_seconds == 18.5

        dialog.test_button.click()
        qtbot.waitUntil(lambda: "연결 성공" in dialog.status_label.text())

        assert len(observed) == 1
        probed_settings, worker_thread_id, cancelled = observed[0]
        assert probed_settings == saved.ai
        assert worker_thread_id != threading.get_ident()
        assert not cancelled
        assert "첫 응답 25ms" in dialog.status_label.text()
        assert "전체 응답 70ms" in dialog.status_label.text()
        assert "번역 내용 검사 1.5ms" in dialog.status_label.text()
    finally:
        runtime.close()


def test_bundled_local_probe_runs_owned_lifecycle_off_ui_thread_and_closes(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "runtime-local-ai")
    paths.ensure()
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(
            minimize_to_tray=False,
            ai=AiSettings(
                provider_mode=AiProviderMode.LOCAL_BUNDLED,
                chat_completions_url=BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
                model=BUNDLED_LOCAL_MODEL_ALIAS,
            ),
        )
    )
    calls: list[tuple[str, str, int, bool]] = []

    class FakeBundledRuntime:
        def __init__(self) -> None:
            self.closed = False

        def ensure_ready(self, url, model, *, is_cancelled) -> bool:
            calls.append((url, model, threading.get_ident(), is_cancelled()))
            return True

        def close(self) -> None:
            self.closed = True

    local_runtime = FakeBundledRuntime()
    monkeypatch.setattr(
        application_module,
        "_probe_external_ai",
        lambda _settings, _is_cancelled: AiConnectionProbeResult(
            status=AiConnectionProbeStatus.SUCCESS,
            transport_succeeded=True,
            first_delta_ms=20.0,
            stream_ms=50.0,
            validation_ms=1.0,
            total_ms=51.0,
            plain_validation_succeeded=True,
            delta_count=1,
        ),
    )

    runtime = build_runtime(paths, bundled_local_ai=local_runtime)  # type: ignore[arg-type]
    try:
        runtime.window.settings_button.click()
        dialog = runtime.window.ai_settings_dialog
        qtbot.waitUntil(dialog.isVisible)
        dialog.test_button.click()
        qtbot.waitUntil(lambda: "연결 성공" in dialog.status_label.text())

        assert len(calls) == 1
        assert calls[0][:2] == (
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
        )
        assert calls[0][2] != threading.get_ident()
        assert calls[0][3] is False
    finally:
        runtime.close()
    assert local_runtime.closed


def test_packaged_runtime_fails_closed_before_creating_user_data_on_manifest_error(
    tmp_path,
    monkeypatch,
) -> None:
    install_root = tmp_path / "installed"
    install_root.mkdir()
    resources = InstallResourceLocator.discover(
        install_root=install_root,
        packaged=True,
        frozen=False,
    )
    paths = AppPaths.from_root(tmp_path / "user-data")

    def fail_verification(_root) -> None:
        raise ReleaseManifestError("tampered tree")

    monkeypatch.setattr(application_module, "verify_release_tree", fail_verification)

    with pytest.raises(ReleaseManifestError, match="tampered tree"):
        build_runtime(paths, install_resources=resources)

    assert not paths.root.exists()


def test_runtime_can_enter_and_leave_the_qt_event_loop(tmp_path) -> None:
    runtime_root = tmp_path / "event-loop"
    smoke_script = """
import sys
from pathlib import Path

from PySide6.QtCore import QTimer

from game_translator.bootstrap.application import build_runtime
from game_translator.infrastructure.config import AppPaths

runtime = build_runtime(AppPaths.from_root(Path(sys.argv[1])))
runtime.window.show()
QTimer.singleShot(0, runtime.app.quit)
exit_code = runtime.app.exec()
runtime.close()
raise SystemExit(exit_code)
"""
    completed = subprocess.run(
        [sys.executable, "-c", smoke_script, str(runtime_root)],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr

    log_path = runtime_root / "logs" / "game-translator.log"
    log_path.replace(log_path.with_name("released-after-event-loop.log"))


def test_build_failure_releases_every_created_resource(
    tmp_path,
    qapp,
    monkeypatch,
) -> None:
    class DisposableEngine:
        def __init__(self) -> None:
            self.dispose_calls = 0

        def dispose(self) -> None:
            self.dispose_calls += 1

    engine = DisposableEngine()
    logging_runtimes = []
    windows = []
    presenter_close_calls: list[bool] = []
    quit_calls: list[bool] = []
    real_configure_logging = application_module.configure_logging
    real_main_window = application_module.MainWindow

    def capture_logging_runtime(*args, **kwargs):
        runtime = real_configure_logging(*args, **kwargs)
        logging_runtimes.append(runtime)
        return runtime

    def capture_window(*args, **kwargs):
        window = real_main_window(*args, **kwargs)
        windows.append(window)
        return window

    def fail_presenter_close(self) -> None:
        presenter_close_calls.append(True)
        raise RuntimeError("api_key=cleanup-secret")

    def fail_tray_start(self) -> bool:
        raise RuntimeError("tray startup failed")

    monkeypatch.setattr(application_module, "configure_logging", capture_logging_runtime)
    monkeypatch.setattr(application_module, "create_sqlite_engine", lambda _path: engine)
    monkeypatch.setattr(
        application_module,
        "initialize_database",
        lambda _engine, **_kwargs: None,
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyProfileRepository",
        lambda _engine: object(),
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyTranslationSettingsRepository",
        lambda _engine: type(
            "TranslationSettingsRepositoryStub",
            (),
            {
                "load": lambda _self, _profile_id: None,
                "get_or_create": lambda _self, _profile_id, _defaults: None,
                "save_ai_prompt": lambda *_args: None,
                "upsert_glossary_entry": lambda *_args: None,
                "delete_glossary_entry": lambda *_args: None,
                "import_glossary_entries": lambda *_args: None,
            },
        )(),
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyLearningRepository",
        lambda _engine: type(
            "LearningRepositoryStub",
            (),
            {
                    "record_fast": lambda _self, _record: (
                        application_module.FastPersistenceOutcome.ADDED
                    ),
                "commit_enrichment": lambda _self, _correlation, _result: None,
                    "append_event": lambda _self, _command: None,
                    "close_session": lambda _self, _session_id, ended_at: None,
                    "lookup_cache": lambda _self, _kind, _key: None,
                    "store_cache": lambda _self, _write: None,
                    "lookup_detail_cache": lambda _self, _descriptor: None,
                    "store_detail_cache": (
                        lambda _self, _descriptor, _result_json: None
                    ),
                },
        )(),
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyDashboardRepository",
        lambda _engine: type(
            "DashboardRepositoryStub",
            (),
            {"load": lambda _self, _request: object()},
        )(),
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyOverlaySettingsRepository",
        lambda _engine: object(),
    )
    monkeypatch.setattr(
        application_module,
        "SqlAlchemyContextSettingsRepository",
        lambda _engine: type(
            "ContextSettingsRepositoryStub",
            (),
            {
                "load": lambda _self, _profile_id: ContextSettings(),
                "save": lambda _self, _profile_id, _settings: None,
                "delete": lambda _self, _profile_id: False,
            },
        )(),
    )
    monkeypatch.setattr(
        application_module,
        "ManageGameProfiles",
        lambda _repository: type(
                "EmptyProfileManager",
                (),
                {
                    "get_active": lambda _self: None,
                    "list": lambda _self: (),
                },
        )(),
    )
    unavailable = Availability(
        CapabilityState.UNAVAILABLE,
        "cleanup test uses no native features",
    )
    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: CapabilityReport(
            unavailable,
            unavailable,
            unavailable,
            unavailable,
        ),
    )
    monkeypatch.setattr(application_module, "MainWindow", capture_window)
    monkeypatch.setattr(application_module.MainPresenter, "close", fail_presenter_close)
    monkeypatch.setattr(application_module.TrayController, "start", fail_tray_start)
    monkeypatch.setattr(qapp, "quit", lambda: quit_calls.append(True))

    with pytest.raises(RuntimeError, match="tray startup failed"):
        build_runtime(AppPaths.from_root(tmp_path / "failed-runtime"))

    assert presenter_close_calls == [True]
    assert engine.dispose_calls == 1
    assert not quit_calls
    assert len(windows) == 1
    assert not isValid(windows[0])
    assert len(logging_runtimes) == 1
    logging_runtimes[0].close()

    log_path = tmp_path / "failed-runtime" / "logs" / "game-translator.log"
    content = log_path.read_text(encoding="utf-8")
    assert "cleanup-secret" not in content
    assert "[REDACTED]" in content
    log_path.replace(log_path.with_name("released-after-failure.log"))


def test_release_skips_database_disposal_while_overlay_save_is_active() -> None:
    class BusyPresenter:
        def close(self) -> bool:
            return False

    class DisposableEngine:
        def __init__(self) -> None:
            self.dispose_calls = 0

        def dispose(self) -> None:
            self.dispose_calls += 1

    engine = DisposableEngine()

    application_module._release_resources(
        app=None,
        window=None,
        tray=None,
        hotkeys=None,
        selector_input=None,
        presenter=BusyPresenter(),
        engine=engine,
        logging_runtime=None,
        quit_application=False,
    )

    assert engine.dispose_calls == 0


def test_release_stops_fast_presenter_then_enrichment_before_database() -> None:
    events: list[str] = []

    class Presenter:
        def close(self) -> bool:
            events.append("presenter")
            return True

    class EnrichmentWorker:
        def close(self) -> bool:
            events.append("enrichment")
            return True

    class TextSourceProvider:
        def close(self) -> None:
            events.append("melonDS")

    class Engine:
        def dispose(self) -> None:
            events.append("database")

    application_module._release_resources(
        app=None,
        window=None,
        tray=None,
        hotkeys=None,
        selector_input=None,
        presenter=Presenter(),
        enrichment_worker=EnrichmentWorker(),
        text_source_provider=TextSourceProvider(),
        engine=Engine(),
        logging_runtime=None,
        quit_application=False,
    )

    assert events == ["presenter", "melonDS", "enrichment", "database"]


def test_release_retries_local_ai_close_then_rejoins_enrichment_before_database(
) -> None:
    events: list[str] = []

    class EnrichmentWorker:
        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> bool:
            self.close_calls += 1
            events.append("enrichment")
            return self.close_calls > 1

    class BundledLocalAi:
        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> None:
            self.close_calls += 1
            events.append("local AI")
            if self.close_calls == 1:
                raise RuntimeError("transient local shutdown failure")

    class Engine:
        def dispose(self) -> None:
            events.append("database")

    enrichment_worker = EnrichmentWorker()
    bundled_local_ai = BundledLocalAi()
    application_module._release_resources(
        app=None,
        window=None,
        tray=None,
        hotkeys=None,
        selector_input=None,
        presenter=None,
        enrichment_worker=enrichment_worker,
        bundled_local_ai=bundled_local_ai,
        engine=Engine(),
        logging_runtime=None,
        quit_application=False,
    )

    assert enrichment_worker.close_calls == 2
    assert bundled_local_ai.close_calls == 2
    assert events == [
        "enrichment",
        "local AI",
        "local AI",
        "enrichment",
        "database",
    ]


def test_release_keeps_database_alive_if_enrichment_remains_active() -> None:
    class EnrichmentWorker:
        def __init__(self) -> None:
            self.close_calls = 0

        def close(self) -> bool:
            self.close_calls += 1
            return False

    class Engine:
        def __init__(self) -> None:
            self.dispose_calls = 0

        def dispose(self) -> None:
            self.dispose_calls += 1

    enrichment_worker = EnrichmentWorker()
    engine = Engine()
    application_module._release_resources(
        app=None,
        window=None,
        tray=None,
        hotkeys=None,
        selector_input=None,
        presenter=None,
        enrichment_worker=enrichment_worker,
        engine=engine,
        logging_runtime=None,
        quit_application=False,
    )

    assert enrichment_worker.close_calls == 2
    assert engine.dispose_calls == 0


def test_tray_controller_can_start_and_stop_idempotently(qapp, monkeypatch) -> None:
    window = MainWindow(
        SystemNativeCapabilities().inspect(),
        minimize_to_tray=True,
    )
    exit_calls: list[bool] = []
    tray = TrayController(qapp, window, lambda: exit_calls.append(True))
    monkeypatch.setattr(
        QSystemTrayIcon,
        "isSystemTrayAvailable",
        staticmethod(lambda: True),
    )

    try:
        assert tray.start()
        assert tray.start()
        assert tray.available
        assert tray._menu is not None
        actions = tray._menu.actions()
        actions[0].trigger()
        actions[-1].trigger()
        qapp.processEvents()
        assert window.isVisible()
        assert exit_calls == [True]

        tray.stop()
        tray.stop()
        assert not tray.available
    finally:
        tray.stop()
        window.close()
        window.deleteLater()


def test_disabling_minimize_to_tray_keeps_last_window_quit_enabled(
    tmp_path,
    qapp,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "no-tray-minimize")
    paths.ensure()
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(minimize_to_tray=False)
    )
    monkeypatch.setattr(
        QSystemTrayIcon,
        "isSystemTrayAvailable",
        staticmethod(lambda: True),
    )

    previous_quit_policy = qapp.quitOnLastWindowClosed()
    qapp.setQuitOnLastWindowClosed(True)
    runtime = build_runtime(paths)
    try:
        assert runtime.tray.available
        assert runtime.app.quitOnLastWindowClosed()
    finally:
        runtime.close()
        qapp.setQuitOnLastWindowClosed(previous_quit_policy)


def test_embedded_runtime_preserves_host_quit_policy_and_event_loop(tmp_path) -> None:
    runtime_root = tmp_path / "embedded-runtime"
    smoke_script = """
import sys
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from game_translator.bootstrap.application import build_runtime
from game_translator.infrastructure.config import AppPaths

app = QApplication([])
app.setApplicationName("Host Application")
app.setQuitOnLastWindowClosed(False)
runtime = build_runtime(AppPaths.from_root(Path(sys.argv[1])))
assert not runtime.owns_application
assert app.applicationName() == "Host Application"
assert not app.quitOnLastWindowClosed()
runtime.window.show()
QTimer.singleShot(0, runtime.close)
QTimer.singleShot(100, lambda: app.exit(42))
exit_code = app.exec()
assert exit_code == 42, exit_code
assert app.applicationName() == "Host Application"
assert not app.quitOnLastWindowClosed()
"""
    completed = subprocess.run(
        [sys.executable, "-c", smoke_script, str(runtime_root)],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr


def test_runtime_phase6_full_client_translation_is_lazy_streamed_and_closed(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "phase6-runtime")
    paths.ensure()
    ai_settings = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
        model="game-translator-rosetta-4b",
        timeout_seconds=5.0,
    )
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(minimize_to_tray=False, ai=ai_settings)
    )
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    candidate = GameWindow(
        window_id=321,
        process_id=654,
        process_name="Game.exe",
        window_class="Game Window",
        title="Phase 6 Runtime",
        client_x=0,
        client_y=0,
        client_width=320,
        client_height=180,
        minimized=False,
    )

    class RuntimeCatalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            return (candidate,)

    class RuntimeCaptureProvider:
        def capture_client(self, window: GameWindow) -> CapturedFrame:
            assert window == candidate
            return CapturedFrame(
                width=4,
                height=3,
                stride=16,
                data=b"\x10\x20\x30\xff" * 12,
                capture_ms=1.5,
            )

    observed_models: list[OcrModelVariant] = []
    ocr_threads: list[int] = []

    class RuntimeOcrProvider:
        def recognize(self, _image, model: OcrModelVariant) -> OcrProviderResult:
            observed_models.append(model)
            ocr_threads.append(threading.get_ident())
            return OcrProviderResult(
                lines=(
                    OcrLine(
                        text="The lantern flickers.",
                        confidence=0.97,
                        bounds=OcrBounds(left=0, top=0, right=20, bottom=10),
                    ),
                ),
                ocr_ms=4,
            )

    clients: list[object] = []
    sent_requests: list[object] = []
    client_threads: list[int] = []

    class RuntimeStreamClient:
        def __init__(self, **options: object) -> None:
            assert options == {
                "chat_completions_url": ai_settings.chat_completions_url,
                "model": ai_settings.model,
                "timeout_seconds": ai_settings.timeout_seconds,
            }
            self.closed = False
            clients.append(self)
            client_threads.append(threading.get_ident())

        def stream(self, request, *, is_cancelled):
            sent_requests.append(request)
            assert not is_cancelled()
            yield TextDelta(request.correlation, "등불이 ")
            yield TextDelta(request.correlation, "깜빡인다.")

        def close(self) -> None:
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
            self.close()

    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "create_window_catalog",
        lambda _capabilities: RuntimeCatalog(),
    )
    monkeypatch.setattr(
        application_module,
        "create_capture_provider",
        lambda _capabilities: RuntimeCaptureProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "_phase6_ocr_modules_available",
        lambda: (True, ""),
    )
    capability_threads: list[int] = []
    monkeypatch.setattr(
        application_module.PaddleOcrCapabilities,
        "inspect",
        lambda _self: capability_threads.append(threading.get_ident()) or available,
    )
    monkeypatch.setattr(
        application_module,
        "create_ocr_provider",
        lambda _availability, **_kwargs: RuntimeOcrProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        RuntimeStreamClient,
    )
    runtime = build_runtime(paths)
    try:
        assert capability_threads == []
        runtime.presenter.refresh_game_windows()
        qtbot.waitUntil(lambda: runtime.window.window_selector.count() == 1)
        runtime.presenter.connect_selected_game()
        runtime.window.translate_test_button.click()
        qtbot.waitUntil(
            lambda: "번역 완료" in runtime.window.translation_status_label.text()
        )

        assert capability_threads[0] != threading.get_ident()
        assert client_threads[0] != threading.get_ident()
        assert ocr_threads[0] != threading.get_ident()
        assert observed_models == [OcrModelVariant.TINY]
        assert len(sent_requests) == 1
        request = sent_requests[0]
        assert request.messages[1].content == "The lantern flickers."
        assert request.json_schema is None
        assert request.correlation.regions[0].region_id == "phase6-full-client"
        assert all(client.closed for client in clients)
        assert runtime.window.translation_preview_label.text() == "등불이 깜빡인다."
    finally:
        runtime.close()


def test_runtime_restores_saved_profile_and_translates_its_default_region(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "phase7-profile-runtime")
    paths.ensure()
    ai_settings = AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
        model="game-translator-rosetta-4b",
        timeout_seconds=5.0,
    )
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(minimize_to_tray=False, ai=ai_settings)
    )
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    candidate = GameWindow(
        window_id=721,
        process_id=722,
        process_name="SavedGame.exe",
        window_class="Saved Game Window",
        title="Saved Game",
        client_x=0,
        client_y=0,
        client_width=8,
        client_height=8,
        minimized=False,
    )

    profile_engine = create_sqlite_engine(
        paths.data / AppSettings().database_filename
    )
    initialize_database(profile_engine)
    manager = ManageGameProfiles(SqlAlchemyProfileRepository(profile_engine))
    draft = manager.new_from_window(candidate, profile_name="Saved Profile")
    default_region = replace(
        draft.default_region,
        name="Dialogue Box",
        rect=NormalizedRect(x=0.25, y=0.25, width=0.5, height=0.5),
        ocr_options=OcrRecognitionOptions(
            model=OcrModelVariant.SMALL,
            confidence_threshold=0.4,
            preprocess=OcrPreprocessOptions(scale=2, grayscale=True),
        ),
    )
    saved = manager.save(replace(draft, regions=(default_region,)))
    preview_store = FileProfilePreviewStore(paths.data / "profile-previews")
    preview_frame = CapturedFrame(
        width=8,
        height=8,
        stride=32,
        data=b"\x10\x20\x30\xff" * 64,
        capture_ms=1,
    )
    preview_path = preview_store.save(
        saved.id,
        saved.updated_at,
        preview_frame,
    )
    orphan_preview_path = preview_store.save(
        str(uuid4()),
        saved.updated_at,
        preview_frame,
    )
    SqlAlchemyContextSettingsRepository(profile_engine).save(
        saved.id,
        ContextSettings(
            previous_sentence_count=1,
            include_previous_translation=True,
        ),
    )
    profile_engine.dispose()

    class RuntimeCatalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            return (candidate,)

    class RuntimeCaptureProvider:
        def capture_client(self, window: GameWindow) -> CapturedFrame:
            assert window == candidate
            return CapturedFrame(
                width=8,
                height=8,
                stride=32,
                data=b"\x10\x20\x30\xff" * 64,
                capture_ms=1,
            )

    observed_ocr: list[tuple[OcrModelVariant, int, int, OcrPixelFormat]] = []

    class RuntimeOcrProvider:
        def recognize(self, image, model: OcrModelVariant) -> OcrProviderResult:
            observed_ocr.append(
                (model, image.width, image.height, image.pixel_format)
            )
            return OcrProviderResult(
                lines=(
                    OcrLine(
                        text="The gate is open.",
                        confidence=0.95,
                        bounds=OcrBounds(left=0, top=0, right=20, bottom=10),
                    ),
                ),
                ocr_ms=2,
            )

    sent_requests: list[object] = []

    class RuntimeStreamClient:
        def __init__(self, **_options: object) -> None:
            self.closed = False

        def stream(self, request, *, is_cancelled):
            assert not is_cancelled()
            sent_requests.append(request)
            yield TextDelta(request.correlation, "문이 열려 있다.")

        def close(self) -> None:
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
            self.close()

    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "create_window_catalog",
        lambda _capabilities: RuntimeCatalog(),
    )
    monkeypatch.setattr(
        application_module,
        "create_capture_provider",
        lambda _capabilities: RuntimeCaptureProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "_phase6_ocr_modules_available",
        lambda: (True, ""),
    )
    monkeypatch.setattr(
        application_module.PaddleOcrCapabilities,
        "inspect",
        lambda _self: available,
    )
    monkeypatch.setattr(
        application_module,
        "create_ocr_provider",
        lambda _availability, **_kwargs: RuntimeOcrProvider(),
    )
    monkeypatch.setattr(
        application_module,
        "OpenAiCompatibleStreamClient",
        RuntimeStreamClient,
    )
    context_load_threads: list[int] = []
    original_context_load = (
        application_module.SqlAlchemyContextSettingsRepository.load
    )

    def load_context_settings(repository, profile_id):
        context_load_threads.append(threading.get_ident())
        return original_context_load(repository, profile_id)

    monkeypatch.setattr(
        application_module.SqlAlchemyContextSettingsRepository,
        "load",
        load_context_settings,
    )

    runtime = build_runtime(paths)
    try:
        assert preview_path.exists()
        assert not orphan_preview_path.exists()
        qtbot.waitUntil(lambda: "자동 재연결됨" in runtime.window.status_label.text())
        assert runtime.presenter._active_profile == saved
        assert "저장된 창 설정 1개" in runtime.window.saved_profiles_label.text()
        assert "예시 화면 보관됨" in runtime.window.saved_profiles_list.item(0).text()
        assert runtime.presenter._profile_preview_paths[saved.id] == str(preview_path)
        saved_item_text = runtime.window.saved_profiles_list.item(0).text()
        assert "Saved Profile · 사용 중" in saved_item_text
        assert "영역 1개" in saved_item_text
        assert runtime.window.translate_test_button.text() == "기본 영역 번역 테스트"

        runtime.window.translate_test_button.click()
        qtbot.waitUntil(
            lambda: len(
                [request for request in sent_requests if request.json_schema is None]
            )
            == 1
            and runtime.presenter._active_task is None
        )
        runtime.window.translate_test_button.click()
        qtbot.waitUntil(
            lambda: len(
                [request for request in sent_requests if request.json_schema is None]
            )
            == 2
            and runtime.presenter._active_task is None
        )
        runtime.presenter.dispatch_hotkey(
            HotkeyInvocation(HotkeyAction.RESET_CONTEXT)
        )
        assert "초기화했습니다" in runtime.window.profile_status_label.text()
        runtime.window.translate_test_button.click()
        qtbot.waitUntil(
            lambda: runtime.presenter._active_task is None
        )

        assert observed_ocr == [
            (OcrModelVariant.SMALL, 8, 8, OcrPixelFormat.GRAY8),
            (OcrModelVariant.SMALL, 8, 8, OcrPixelFormat.GRAY8),
            (OcrModelVariant.SMALL, 8, 8, OcrPixelFormat.GRAY8),
        ]
        assert context_load_threads
        assert all(
            thread_id != threading.get_ident()
            for thread_id in context_load_threads
        )
        first, second = (
            request for request in sent_requests if request.json_schema is None
        )
        assert first.correlation.regions[0].region_id == saved.default_region_id
        assert first.context_provenance is not None
        assert first.context_provenance.selected_sentence_count == 0
        assert second.context_provenance is not None
        assert second.context_provenance.selected_sentence_count == 1
        assert "The gate is open." in second.messages[0].content
        assert "문이 열려 있다." in second.messages[0].content
        assert second.messages[-1].content == "The gate is open."
        assert len(
            [request for request in sent_requests if request.json_schema is None]
        ) == 2
        with runtime.engine.connect() as connection:
            cache_hits = connection.exec_driver_sql(
                "SELECT pm.cache_hit FROM performance_metrics pm "
                "JOIN translation_requests tr "
                "ON tr.id = pm.translation_request_id "
                "WHERE tr.request_type = 'FAST' ORDER BY tr.completed_at"
            ).scalars().all()
        assert cache_hits == [False, False, True]
        for private_value in (
            saved.id,
            saved.default_region_id,
            second.correlation.session_id,
            second.context_provenance.context_hash,
        ):
            assert all(
                private_value not in message.content for message in second.messages
            )
        assert runtime.window.translation_preview_label.text() == "문이 열려 있다."
    finally:
        runtime.close()


def test_runtime_starts_with_missing_ocr_and_disables_phase6_action(
    tmp_path,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "missing-ocr-runtime")
    paths.ensure()
    JsonSettingsStore(paths.config / "settings.json").save(
        AppSettings(
            minimize_to_tray=False,
            ai=AiSettings(
                provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
                chat_completions_url=(
                    "http://127.0.0.1:18080/v1/chat/completions"
                ),
                model="game-translator-rosetta-4b",
            ),
        )
    )
    monkeypatch.setattr(
        application_module,
        "_phase6_ocr_modules_available",
        lambda: (False, "OCR 실행 모듈이 설치되어 있지 않습니다."),
    )
    inspect_calls: list[bool] = []
    monkeypatch.setattr(
        application_module.PaddleOcrCapabilities,
        "inspect",
        lambda _self: inspect_calls.append(True),
    )

    runtime = build_runtime(paths)
    try:
        assert inspect_calls == []
        assert not runtime.window.translate_test_button.isEnabled()
        assert "OCR 실행 모듈" in runtime.window.translate_test_button.toolTip()
    finally:
        runtime.close()
