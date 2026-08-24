import threading

from game_translator.application.use_cases import (
    CaptureGameRegion,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
    TrackGameWindow,
)
from game_translator.domain.hotkey import HotkeyAction, HotkeyInvocation
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    GameWindow,
)
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.infrastructure.config import AiProviderMode, AiSettings
from game_translator.presentation.qt.main_presenter import MainPresenter
from game_translator.presentation.qt.main_window import MainWindow


class _Catalog:
    def __init__(self, window: GameWindow) -> None:
        self._window = window

    def list_visible(self) -> tuple[GameWindow, ...]:
        return (self._window,)


class _UnusedCaptureProvider:
    def capture_client(self, _window: GameWindow):
        raise AssertionError("The presenter runner owns the focused translation test.")


def _translation_result(
    status: DefaultRegionTranslationStatus,
) -> DefaultRegionTranslationResult:
    succeeded = status is DefaultRegionTranslationStatus.SUCCEEDED
    return DefaultRegionTranslationResult(
        status=status,
        correlation=TranslationCorrelation(
            request_id="phase8-request",
            capture_group_id="phase8-capture",
            session_id="phase8-session",
            stage=TranslationStage.STAGE_1,
            regions=(RegionSentenceCorrelation("default", "sentence"),),
        ),
        source_text="The lantern flickers." if succeeded else None,
        translation="등불이 깜빡인다." if succeeded else None,
        mean_confidence=0.97 if succeeded else None,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=50 if succeeded else None,
            stage1_first_preview_ms=60 if succeeded else None,
            stage1_ai_ms=80 if succeeded else 0,
            total_stage1_ms=100,
        ),
    )


def test_hotkeys_cancel_coalesce_and_drain_while_profile_activation_stays_off_ui(
    qtbot,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    game = GameWindow(
        window_id=808,
        process_id=809,
        process_name="Game.exe",
        window_class="Game Window",
        title="Phase 8",
        client_x=0,
        client_y=0,
        client_width=1280,
        client_height=720,
        minimized=False,
    )
    first_started = threading.Event()
    first_cancelled = threading.Event()
    wait_tick = threading.Event()
    runner_threads: list[int] = []
    profile_threads: list[int] = []
    profile_applied = threading.Event()

    def run_translation(_window, is_cancelled, _is_current, _preview_sink):
        runner_threads.append(threading.get_ident())
        if len(runner_threads) == 1:
            first_started.set()
            while not is_cancelled():
                wait_tick.wait(timeout=0.01)
            first_cancelled.set()
            return _translation_result(DefaultRegionTranslationStatus.CANCELLED)
        return _translation_result(DefaultRegionTranslationStatus.SUCCEEDED)

    def apply_profile(_profile) -> None:
        profile_threads.append(threading.get_ident())
        profile_applied.set()

    presenter = MainPresenter(
        window,
        TrackGameWindow(_Catalog(game)),
        CaptureGameRegion(_UnusedCaptureProvider()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase8-test",
        ),
        run_default_translation=run_translation,
        on_active_profile_changed=apply_profile,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()

    translate_default = HotkeyInvocation(HotkeyAction.TRANSLATE_DEFAULT)
    presenter.dispatch_hotkey(translate_default)
    qtbot.waitUntil(first_started.is_set)

    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.SHOW_SHORTCUT_HELP))
    qtbot.wait(50)
    assert not first_cancelled.is_set()
    presenter.dispatch_hotkey(translate_default)

    qtbot.waitUntil(first_cancelled.is_set)
    qtbot.waitUntil(lambda: len(runner_threads) == 2)
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert "번역 완료" in window.translation_status_label.text(), repr(
        window.translation_status_label.text()
    )
    assert all(thread_id != threading.get_ident() for thread_id in runner_threads)

    presenter._set_active_profile(None)
    assert profile_applied.wait(timeout=1)
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert len(profile_threads) == 1
    assert profile_threads[0] != threading.get_ident()

    presenter.dispatch_hotkey(translate_default)
    assert presenter._pending_hotkey == translate_default
    presenter.close()
    qtbot.wait(50)

    assert presenter._pending_hotkey is None
    assert len(runner_threads) == 2
