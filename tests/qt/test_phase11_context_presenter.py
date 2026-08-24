from __future__ import annotations

import threading
from datetime import UTC, datetime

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
    NormalizedRect,
    RegionType,
)
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.config import AiProviderMode, AiSettings
from game_translator.presentation.qt.main_presenter import MainPresenter
from game_translator.presentation.qt.main_window import MainWindow

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
REGION_ID = "22222222-2222-4222-8222-222222222222"


class _Catalog:
    def __init__(self, window: GameWindow) -> None:
        self._window = window

    def list_visible(self) -> tuple[GameWindow, ...]:
        return (self._window,)


class _UnusedCaptureProvider:
    def capture_client(self, _window: GameWindow):
        raise AssertionError("The focused runner owns translation.")


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0.5, 1, 0.5),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id="33333333-3333-4333-8333-333333333333",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game Window", r"\AGame\Z"),
        default_region_id=REGION_ID,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def _result() -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=TranslationCorrelation(
            request_id="phase11-request",
            capture_group_id="phase11-capture",
            session_id="phase11-session",
            stage=TranslationStage.STAGE_1,
            regions=(RegionSentenceCorrelation(REGION_ID, "phase11-sentence"),),
        ),
        source_text="Wait here.",
        translation="여기서 기다려.",
        mean_confidence=0.95,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=10,
            stage1_first_preview_ms=11,
            stage1_ai_ms=20,
            total_stage1_ms=30,
        ),
    )


def test_reset_hotkey_executes_immediately_during_translation(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    game = GameWindow(
        window_id=811,
        process_id=812,
        process_name="Game.exe",
        window_class="Game Window",
        title="Game",
        client_x=0,
        client_y=0,
        client_width=1280,
        client_height=720,
        minimized=False,
    )
    started = threading.Event()
    release = threading.Event()
    cancellation_seen = threading.Event()
    reset_calls: list[tuple[str, int]] = []

    def run_translation(_window, is_cancelled, _is_current, _preview_sink):
        started.set()
        while not release.wait(timeout=0.01):
            if is_cancelled():
                cancellation_seen.set()
        return _result()

    def reset_context(profile_id: str) -> int:
        reset_calls.append((profile_id, threading.get_ident()))
        return 7

    presenter = MainPresenter(
        window,
        TrackGameWindow(_Catalog(game)),
        CaptureGameRegion(_UnusedCaptureProvider()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase11-test",
        ),
        run_default_translation=run_translation,
        reset_context=reset_context,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    presenter._active_profile = _profile()
    window.set_active_profile(presenter._active_profile)

    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.TRANSLATE_DEFAULT))
    qtbot.waitUntil(started.is_set)
    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.RESET_CONTEXT))

    assert reset_calls == [(PROFILE_ID, threading.get_ident())]
    assert not cancellation_seen.is_set()
    assert presenter._pending_hotkey is None
    assert "초기화했습니다" in window.profile_status_label.text()

    release.set()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert presenter.close() is True
