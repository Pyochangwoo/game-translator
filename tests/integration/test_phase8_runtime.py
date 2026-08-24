import threading

import game_translator.bootstrap.application as application_module
from game_translator.application.use_cases import ManageGameProfiles
from game_translator.bootstrap.application import build_runtime
from game_translator.domain.hotkey import HotkeyAction, HotkeyInvocation
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    GameWindow,
)
from game_translator.infrastructure.config import AppPaths, AppSettings
from game_translator.infrastructure.persistence import (
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    initialize_database,
)


class _Registrar:
    def __init__(self, close_order: list[str]) -> None:
        self._close_order = close_order
        self.handler = None
        self.registrations = ()
        self.closed = False
        self.start_threads: list[int] = []
        self.replace_threads: list[int] = []
        self.close_threads: list[int] = []

    def start(self, handler) -> None:
        self.start_threads.append(threading.get_ident())
        self.handler = handler

    def replace_all(self, registrations) -> None:
        self.replace_threads.append(threading.get_ident())
        self.registrations = registrations

    def clear(self) -> None:
        self.registrations = ()

    def close(self) -> None:
        self.close_threads.append(threading.get_ident())
        self._close_order.append("hotkeys")
        self.closed = True


class _StyleAdapter:
    def apply(self, _window_id: int, *, click_through: bool) -> None:
        assert click_through

    def show_no_activate(self, _window_id: int) -> None:
        return None


def test_runtime_starts_active_profile_hotkeys_queues_native_callback_and_closes_first(
    tmp_path,
    qtbot,
    monkeypatch,
) -> None:
    paths = AppPaths.from_root(tmp_path / "phase8-runtime")
    paths.ensure()
    engine = create_sqlite_engine(paths.data / AppSettings().database_filename)
    initialize_database(engine)
    profile_manager = ManageGameProfiles(SqlAlchemyProfileRepository(engine))
    active_profile = profile_manager.create_from_window(
        GameWindow(
            window_id=1808,
            process_id=1809,
            process_name="SavedGame.exe",
            window_class="Saved Game Window",
            title="Saved Phase 8 Game",
            client_x=0,
            client_y=0,
            client_width=1280,
            client_height=720,
            minimized=False,
        )
    )
    engine.dispose()

    available = Availability(CapabilityState.AVAILABLE)
    unavailable = Availability(CapabilityState.UNAVAILABLE, "test unavailable")
    capabilities = CapabilityReport(
        window_detection=unavailable,
        capture=unavailable,
        global_hotkeys=available,
        system_tray=unavailable,
    )
    close_order: list[str] = []
    registrar = _Registrar(close_order)
    dispatch_threads: list[int] = []
    original_dispatch = application_module.MainPresenter.dispatch_hotkey
    original_presenter_close = application_module.MainPresenter.close

    def observe_dispatch(self, invocation) -> None:
        dispatch_threads.append(threading.get_ident())
        original_dispatch(self, invocation)

    def observe_presenter_close(self) -> bool:
        close_order.append("presenter")
        return original_presenter_close(self)

    monkeypatch.setattr(
        application_module.SystemNativeCapabilities,
        "inspect",
        lambda _self: capabilities,
    )
    monkeypatch.setattr(
        application_module,
        "create_global_hotkey_registrar",
        lambda _capabilities: registrar,
    )
    monkeypatch.setattr(
        application_module.MainPresenter,
        "dispatch_hotkey",
        observe_dispatch,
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
    monkeypatch.setattr(
        application_module,
        "WindowsOverlayStyleAdapter",
        _StyleAdapter,
    )

    runtime = build_runtime(paths)
    try:
        assert runtime.hotkeys is not None
        assert (
            runtime.hotkeys.configuration.effective.profile_id
            == active_profile.id
        )
        assert registrar.handler is not None
        assert registrar.registrations
        assert registrar.start_threads == registrar.replace_threads
        assert registrar.start_threads[0] != threading.get_ident()

        worker = threading.Thread(
            target=lambda: registrar.handler(
                HotkeyInvocation(HotkeyAction.SHOW_SHORTCUT_HELP)
            )
        )
        worker.start()
        worker.join(timeout=1)
        assert not worker.is_alive()

        qtbot.waitUntil(lambda: bool(dispatch_threads))
        assert dispatch_threads == [threading.get_ident()]
        qtbot.waitUntil(runtime.window.shortcut_help_overlay.isVisible)

        runtime.presenter.open_hotkey_settings()
        dialog = runtime.window.hotkey_settings_dialog
        qtbot.waitUntil(dialog.isVisible)
        replacement_count = len(registrar.replace_threads)
        runtime.presenter.save_hotkey_settings(dialog.build_save_request())
        qtbot.waitUntil(lambda: runtime.presenter._active_task is None)
        assert "저장하고 즉시 적용" in dialog.status_label.text()
        assert len(registrar.replace_threads) == replacement_count + 1
        assert registrar.replace_threads[-1] != threading.get_ident()
    finally:
        runtime.close()

    assert registrar.closed
    assert registrar.close_threads[0] != threading.get_ident()
    assert close_order[:2] == ["presenter", "hotkeys"]
