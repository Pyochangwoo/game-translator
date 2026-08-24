from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event, Timer, get_ident

from game_translator.application.use_cases import (
    CaptureGameRegion,
    DefaultRegionTranslationPreview,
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
from game_translator.domain.overlay import OverlayMode, OverlaySettings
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
OVERLAY_ID = "33333333-3333-4333-8333-333333333333"
SECOND_PROFILE_ID = "55555555-5555-4555-8555-555555555555"
SECOND_OVERLAY_ID = "66666666-6666-4666-8666-666666666666"


class MutableCatalog:
    def __init__(self, window: GameWindow) -> None:
        self.window = window

    def list_visible(self) -> tuple[GameWindow, ...]:
        return (self.window,)


class UnusedCaptureProvider:
    def capture_client(self, _window: GameWindow):
        raise AssertionError("the focused runner owns translation")


class FailingStyleAdapter:
    def apply(self, _window_id: int, *, click_through: bool) -> None:
        assert isinstance(click_through, bool)
        raise OSError("injected native style failure")

    def show_no_activate(self, _window_id: int) -> None:
        raise AssertionError("show must not follow a failed style apply")


def _capabilities() -> CapabilityReport:
    available = Availability(CapabilityState.AVAILABLE)
    return CapabilityReport(available, available, available, available)


def _window() -> GameWindow:
    return GameWindow(
        window_id=901,
        process_id=902,
        process_name="Game.exe",
        window_class="Game",
        title="Game",
        client_x=100,
        client_y=200,
        client_width=1000,
        client_height=600,
        minimized=False,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id="44444444-4444-4444-8444-444444444444",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game", "Game"),
        default_region_id=REGION_ID,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def _settings() -> OverlaySettings:
    return OverlaySettings(
        id=OVERLAY_ID,
        profile_id=PROFILE_ID,
        mode=OverlayMode.VISIBLE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
    )


def _correlation(region_id: str = REGION_ID) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id="phase9-request",
        capture_group_id="phase9-capture",
        session_id="phase9-session",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation(region_id, "phase9-sentence"),),
    )


def _result(region_id: str = REGION_ID) -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=_correlation(region_id),
        source_text="The gate is open.",
        translation="문이 열려 있다.",
        mean_confidence=0.97,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=50,
            stage1_first_preview_ms=50,
            stage1_ai_ms=80,
            total_stage1_ms=100,
        ),
    )


def _preview(region_id: str = REGION_ID) -> DefaultRegionTranslationPreview:
    return DefaultRegionTranslationPreview(
        correlation=_correlation(region_id),
        source_text="The gate is open.",
        translation="문이 열려",
        first_delta_ms=50,
    )


def _presenter(
    qtbot,
    *,
    profile: GameProfile | None,
    settings: OverlaySettings | None,
    runner,
    load_overlay_settings=None,
    save_overlay_settings=None,
    style_adapter=None,
    shutdown_wait_seconds: float = 1.0,
) -> tuple[MainWindow, MainPresenter, MutableCatalog]:
    window = MainWindow(
        _capabilities(),
        minimize_to_tray=False,
        overlay_style_adapter=style_adapter,
    )
    qtbot.addWidget(window)
    window.show()
    catalog = MutableCatalog(_window())
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(UnusedCaptureProvider()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase9-test",
        ),
        run_default_translation=runner,
        active_profile=profile,
        initial_overlay_settings=settings,
        load_overlay_settings=load_overlay_settings,
        save_overlay_settings=save_overlay_settings,
        poll_interval_ms=10_000,
        shutdown_wait_seconds=shutdown_wait_seconds,
    )
    presenter.bind()
    if profile is None:
        presenter.refresh_game_windows()
        qtbot.waitUntil(lambda: window.window_selector.count() == 1)
        presenter.connect_selected_game()
    qtbot.waitUntil(
        lambda: presenter._tracker.current is not None
        and presenter._active_task is None
    )
    assert presenter._tracker.current is not None
    return window, presenter, catalog


def test_profile_translation_commits_plain_overlay_card(qtbot) -> None:
    def runner(_window, _cancelled, _current, preview_sink):
        preview_sink.update(_preview())
        return _result()

    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=runner,
    )
    presenter.translate_connected_game()

    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert "번역 완료" in window.translation_status_label.text()
    view = window.translation_overlay.view
    assert view is not None
    assert len(view.cards) == 1
    assert view.cards[0].translation == "문이 열려 있다."
    assert not view.cards[0].provisional
    assert view.target.is_current(_profile(), _window())
    presenter.close()


def test_overlay_buttons_report_visible_state_and_work_without_cards(qtbot) -> None:
    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
    )

    assert window.overlay_toggle_button.text() == "번역 화면 숨기기"
    window.overlay_toggle_button.click()

    assert presenter._overlay_settings is not None
    assert presenter._overlay_settings.mode is OverlayMode.HIDDEN
    assert window.overlay_toggle_button.text() == "번역 화면 표시"
    assert window.overlay_status_label.text() == "번역 화면을 숨겼습니다."

    window.overlay_toggle_button.click()

    assert presenter._overlay_settings.mode is OverlayMode.VISIBLE
    assert window.overlay_toggle_button.text() == "번역 화면 숨기기"
    assert "다음 번역 결과부터" in window.overlay_status_label.text()
    presenter.close()


def test_overlay_buttons_reenable_disabled_overlay(qtbot) -> None:
    disabled = replace(_settings(), mode=OverlayMode.DISABLED)
    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=disabled,
        runner=lambda *_args: _result(),
    )

    assert window.overlay_edit_button.isEnabled()
    assert window.overlay_toggle_button.text() == "번역 화면 표시"
    window.overlay_toggle_button.click()

    assert presenter._overlay_settings is not None
    assert presenter._overlay_settings.mode is OverlayMode.VISIBLE
    assert window.overlay_toggle_button.text() == "번역 화면 숨기기"

    presenter.toggle_overlay_visibility()
    assert presenter._overlay_settings.mode is OverlayMode.HIDDEN
    window.overlay_edit_button.click()

    assert presenter._overlay_settings.mode is OverlayMode.EDITING
    assert window.translation_overlay.isVisible()
    assert window.overlay_edit_button.text() == "카드 번역창 조절 끝내기"
    assert "드래그" in window.overlay_status_label.text()
    presenter.close()


def test_overlay_edit_hotkey_is_transient_and_exit_persists_visible_mode(qtbot) -> None:
    saved: list[OverlaySettings] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        saved.append(settings)
        return settings

    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
    )

    invocation = HotkeyInvocation(HotkeyAction.TOGGLE_OVERLAY_EDITING)
    presenter.dispatch_hotkey(invocation)

    assert presenter._overlay_settings is not None
    assert presenter._overlay_settings.mode is OverlayMode.EDITING
    assert not presenter._overlay_settings.locked
    assert window.translation_overlay.isVisible()
    assert saved == []
    assert "Ctrl+Alt+Shift+M" in window.overlay_status_label.text()

    presenter.dispatch_hotkey(invocation)

    qtbot.waitUntil(lambda: len(saved) == 1)
    assert presenter._overlay_settings.mode is OverlayMode.VISIBLE
    assert presenter._overlay_settings.locked
    assert saved[0].mode is OverlayMode.VISIBLE
    assert saved[0].locked
    presenter.close()


def test_overlay_edit_release_saves_geometry_without_persisting_edit_mode(qtbot) -> None:
    saved: list[OverlaySettings] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        saved.append(settings)
        return settings

    _window_widget, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
    )
    presenter.dispatch_hotkey(
        HotkeyInvocation(HotkeyAction.TOGGLE_OVERLAY_EDITING)
    )
    current = presenter._overlay_settings
    assert current is not None
    edited_rect = NormalizedRect(0.2, 0.3, 0.6, 0.4)

    presenter.persist_edited_overlay_settings(
        replace(current, rect=edited_rect, mode=OverlayMode.EDITING, locked=False)
    )

    qtbot.waitUntil(lambda: len(saved) == 1)
    assert presenter._overlay_settings is not None
    assert presenter._overlay_settings.mode is OverlayMode.EDITING
    assert presenter._overlay_settings.rect == edited_rect
    assert saved[0].mode is OverlayMode.VISIBLE
    assert saved[0].locked
    assert saved[0].rect == edited_rect
    presenter.close()


def test_same_profile_reload_keeps_latest_pending_edit_geometry(qtbot) -> None:
    save_started = Event()
    release_save = Event()
    saved: list[OverlaySettings] = []
    stored = _settings()

    def save(settings: OverlaySettings) -> OverlaySettings:
        save_started.set()
        assert release_save.wait(timeout=1)
        saved.append(settings)
        return settings

    def load(profile_id: str) -> OverlaySettings:
        assert profile_id == PROFILE_ID
        return stored

    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=stored,
        runner=lambda *_args: _result(),
        load_overlay_settings=load,
        save_overlay_settings=save,
    )
    edited_rect = NormalizedRect(0.2, 0.3, 0.6, 0.4)
    try:
        presenter.toggle_overlay_editing()
        current = presenter._overlay_settings
        assert current is not None
        presenter.persist_edited_overlay_settings(
            replace(current, rect=edited_rect)
        )
        assert save_started.wait(timeout=1)

        profile = presenter._active_profile
        assert profile is not None
        presenter._set_active_profile(
            replace(profile, updated_at=profile.updated_at + timedelta(seconds=1))
        )
        qtbot.waitUntil(lambda: presenter._active_task is None)

        assert presenter._overlay_settings is not None
        assert presenter._overlay_settings.rect == edited_rect
        assert presenter._overlay_settings.mode is OverlayMode.VISIBLE
        assert window.translation_overlay.view is None

        release_save.set()
        qtbot.waitUntil(lambda: presenter._overlay_save_task is None)
        assert presenter.close()

        assert [settings.rect for settings in saved] == [edited_rect]
        assert all(settings.mode is OverlayMode.VISIBLE for settings in saved)
    finally:
        release_save.set()
        presenter.close()


def test_explicit_hide_discards_game_surface_cards_but_keeps_main_result(
    qtbot,
) -> None:
    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
    )
    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is None)

    view = window.translation_overlay.view
    assert view is not None and len(view.cards) == 1
    assert window.translation_preview_label.text() == "문이 열려 있다."
    confirmed_translation = window._confirmed_translation
    assert confirmed_translation is not None

    window.overlay_toggle_button.click()

    assert presenter._overlay_settings is not None
    assert presenter._overlay_settings.mode is OverlayMode.HIDDEN
    assert window.translation_overlay.view is None
    assert not presenter._overlay_confirmed_cards
    assert not presenter._overlay_preview_cards
    assert not window.inplace_translation_overlay.isVisible()
    assert window._confirmed_translation == confirmed_translation
    assert window.translation_preview_label.text() == "문이 열려 있다."

    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    window.overlay_toggle_button.click()

    assert presenter._overlay_settings.mode is OverlayMode.VISIBLE
    assert window.translation_overlay.view is None
    assert not window.translation_overlay.isVisible()
    assert window.translation_preview_label.text() == "문이 열려 있다."
    presenter.close()


def test_full_client_fallback_never_renders_game_overlay(qtbot) -> None:
    def runner(_window, _cancelled, _current, preview_sink):
        preview_sink.update(_preview("phase6-full-client"))
        return _result("phase6-full-client")

    window, presenter, _catalog = _presenter(
        qtbot,
        profile=None,
        settings=None,
        runner=runner,
    )

    presenter.translate_connected_game()

    qtbot.waitUntil(lambda: "번역 완료" in window.translation_status_label.text())
    assert window.translation_overlay.view is None
    assert not window.translation_overlay.isVisible()
    presenter.close()


def test_profile_revision_change_rejects_overlay_but_keeps_main_result(qtbot) -> None:
    preview_sent = Event()
    release = Event()

    def runner(_window, _cancelled, _current, preview_sink):
        preview_sink.update(_preview())
        preview_sent.set()
        assert release.wait(timeout=1)
        return _result()

    profile = _profile()
    window, presenter, _catalog = _presenter(
        qtbot,
        profile=profile,
        settings=_settings(),
        runner=runner,
    )
    presenter.translate_connected_game()
    assert preview_sent.wait(timeout=1)
    qtbot.waitUntil(lambda: window.translation_overlay.view is not None)
    revised = replace(profile, updated_at=profile.updated_at + timedelta(seconds=1))
    presenter._active_profile = revised
    window.set_active_profile(revised)
    release.set()

    qtbot.waitUntil(lambda: "번역 완료" in window.translation_status_label.text())
    assert window.translation_preview_label.text() == "문이 열려 있다."
    assert window.translation_overlay.view is None
    assert not window.translation_overlay.isVisible()
    presenter.close()


def test_client_geometry_change_rejects_late_overlay_but_keeps_main_result(
    qtbot,
) -> None:
    preview_sent = Event()
    release = Event()

    def runner(_window, _cancelled, _current, preview_sink):
        preview_sink.update(_preview())
        preview_sent.set()
        assert release.wait(timeout=1)
        return _result()

    window, presenter, catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=runner,
    )
    presenter.translate_connected_game()
    assert preview_sent.wait(timeout=1)
    qtbot.waitUntil(lambda: window.translation_overlay.view is not None)
    catalog.window = replace(catalog.window, client_x=110, dpi=144)
    release.set()

    qtbot.waitUntil(lambda: "번역 완료" in window.translation_status_label.text())
    assert window.translation_preview_label.text() == "문이 열려 있다."
    assert window.translation_overlay.view is None
    presenter.close()


def test_native_overlay_failure_does_not_discard_main_translation(qtbot) -> None:
    def runner(_window, _cancelled, _current, preview_sink):
        preview_sink.update(_preview())
        return _result()

    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=runner,
        style_adapter=FailingStyleAdapter(),
    )

    presenter.translate_connected_game()

    qtbot.waitUntil(lambda: "번역 완료" in window.translation_status_label.text())
    assert window.translation_preview_label.text() == "문이 열려 있다."
    assert window.translation_overlay.view is None
    assert not window.overlay_toggle_button.isEnabled()
    presenter.close()


def test_overlay_mode_saves_are_serialized_and_latest_snapshot_wins(qtbot) -> None:
    first_started = Event()
    release_first = Event()
    saves: list[tuple[OverlayMode, int]] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        if not saves:
            first_started.set()
            assert release_first.wait(timeout=1)
        saves.append((settings.mode, get_ident()))
        return settings

    _window_widget, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
    )

    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.TOGGLE_OVERLAY))
    assert first_started.wait(timeout=1)
    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.TOGGLE_OVERLAY))
    release_first.set()

    qtbot.waitUntil(lambda: len(saves) == 2)
    assert [mode for mode, _thread_id in saves] == [
        OverlayMode.HIDDEN,
        OverlayMode.VISIBLE,
    ]
    assert all(thread_id != get_ident() for _mode, thread_id in saves)
    assert presenter._overlay_settings is not None
    assert presenter._overlay_settings.mode is OverlayMode.VISIBLE
    presenter.close()


def test_overlay_save_coalescing_preserves_each_profile_latest_snapshot(qtbot) -> None:
    first_started = Event()
    release_first = Event()
    saves: list[tuple[str, OverlayMode]] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        if not saves:
            first_started.set()
            assert release_first.wait(timeout=1)
        saves.append((settings.profile_id, settings.mode))
        return settings

    _window_widget, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
    )
    presenter.toggle_overlay_visibility()
    assert first_started.wait(timeout=1)
    presenter._queue_overlay_save(
        replace(
            _settings(),
            id=SECOND_OVERLAY_ID,
            profile_id=SECOND_PROFILE_ID,
        )
    )
    presenter.toggle_overlay_visibility()
    release_first.set()

    qtbot.waitUntil(lambda: len(saves) == 3)
    assert saves == [
        (PROFILE_ID, OverlayMode.HIDDEN),
        (SECOND_PROFILE_ID, OverlayMode.VISIBLE),
        (PROFILE_ID, OverlayMode.VISIBLE),
    ]
    presenter.close()


def test_failed_profile_overlay_save_does_not_starve_another_profile(qtbot) -> None:
    first_started = Event()
    release_first = Event()
    attempts: list[str] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        attempts.append(settings.profile_id)
        if settings.profile_id == PROFILE_ID:
            first_started.set()
            assert release_first.wait(timeout=1)
            raise OSError("injected Profile A save failure")
        return settings

    _window_widget, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
    )
    presenter.toggle_overlay_visibility()
    assert first_started.wait(timeout=1)
    presenter._queue_overlay_save(
        replace(
            _settings(),
            id=SECOND_OVERLAY_ID,
            profile_id=SECOND_PROFILE_ID,
        )
    )
    release_first.set()

    qtbot.waitUntil(lambda: attempts.count(SECOND_PROFILE_ID) == 1)
    assert attempts == [PROFILE_ID, SECOND_PROFILE_ID]
    assert not presenter._pending_overlay_saves
    presenter.close()


def test_overlay_load_survives_profile_hotkey_activation_failure(qtbot) -> None:
    window = MainWindow(_capabilities(), minimize_to_tray=False)
    qtbot.addWidget(window)
    profile = _profile()
    loaded = Event()

    def fail_hotkeys(_profile):
        raise OSError("injected hotkey failure")

    def load_overlay(_profile_id: str) -> OverlaySettings:
        loaded.set()
        return _settings()

    presenter = MainPresenter(
        window,
        TrackGameWindow(MutableCatalog(_window())),
        CaptureGameRegion(UnusedCaptureProvider()),
        on_active_profile_changed=fail_hotkeys,
        load_overlay_settings=load_overlay,
    )
    presenter.bind()

    presenter._set_active_profile(profile)

    assert loaded.wait(timeout=1)
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert presenter._overlay_settings == _settings()
    assert "이전 단축키" in window.profile_status_label.text()
    presenter.close()


def test_malformed_translation_completion_clears_provisional_overlay(qtbot) -> None:
    window, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
    )
    live_window = presenter._tracker.current
    assert live_window is not None
    presenter._translation_overlay_target = presenter._overlay_target_for(live_window)
    presenter._active_operation = "translation"
    presenter._task_progressed(_preview())
    assert window.translation_overlay.view is not None

    presenter._task_succeeded(object())

    assert window.translation_overlay.view is None
    assert not window.translation_overlay.isVisible()
    presenter.close()


def test_close_drains_latest_overlay_save_with_bounded_wait(qtbot) -> None:
    first_started = Event()
    release = Event()
    saves: list[OverlayMode] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        first_started.set()
        release.wait(timeout=1)
        saves.append(settings.mode)
        return settings

    _window_widget, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
        shutdown_wait_seconds=0.1,
    )
    presenter.toggle_overlay_visibility()
    assert first_started.wait(timeout=1)
    presenter.toggle_overlay_visibility()

    release_timer = Timer(0.01, release.set)
    release_timer.start()
    drained = presenter.close()
    release_timer.join(timeout=1)

    assert drained
    assert not presenter._pending_overlay_saves
    assert saves == [OverlayMode.HIDDEN, OverlayMode.VISIBLE]


def test_close_drains_other_profile_after_deleted_profile_save_fails(qtbot) -> None:
    first_started = Event()
    release_first = Event()
    attempts: list[str] = []

    def save(settings: OverlaySettings) -> OverlaySettings:
        attempts.append(settings.profile_id)
        if settings.profile_id == PROFILE_ID:
            first_started.set()
            assert release_first.wait(timeout=1)
            raise OSError("deleted Profile save failed")
        return settings

    _window_widget, presenter, _catalog = _presenter(
        qtbot,
        profile=_profile(),
        settings=_settings(),
        runner=lambda *_args: _result(),
        save_overlay_settings=save,
        shutdown_wait_seconds=0.2,
    )
    presenter.toggle_overlay_visibility()
    assert first_started.wait(timeout=1)
    presenter._queue_overlay_save(
        replace(
            _settings(),
            id=SECOND_OVERLAY_ID,
            profile_id=SECOND_PROFILE_ID,
        )
    )
    presenter._overlay_settings = None
    release_timer = Timer(0.01, release_first.set)
    release_timer.start()

    drained = presenter.close()
    release_timer.join(timeout=1)

    assert drained
    assert attempts == [PROFILE_ID, SECOND_PROFILE_ID]
    assert not presenter._pending_overlay_saves
