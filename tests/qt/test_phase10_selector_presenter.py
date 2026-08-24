from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event, get_ident

import pytest
from PySide6.QtWidgets import QLabel

from game_translator.application.hotkeys import (
    DEFAULT_GLOBAL_HOTKEY_BINDINGS,
    HotkeyConfiguration,
    resolve_effective_hotkeys,
)
from game_translator.application.selector_input import RegionSelectorInput
from game_translator.application.use_cases import (
    CaptureGameRegion,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
    TrackGameWindow,
)
from game_translator.domain.hotkey import (
    HotkeyAction,
    HotkeyBinding,
    HotkeyChord,
    HotkeyInvocation,
)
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
GAME_ID = "22222222-2222-4222-8222-222222222222"
DEFAULT_ID = "33333333-3333-4333-8333-333333333333"
ADDITIONAL_ID = "44444444-4444-4444-8444-444444444444"
OTHER_ID = "55555555-5555-4555-8555-555555555555"
DISABLED_ID = "66666666-6666-4666-8666-666666666666"
DIRECT_BINDING_ID = "77777777-7777-4777-8777-777777777777"


class MutableCatalog:
    def __init__(self, window: GameWindow) -> None:
        self.window = window

    def list_visible(self) -> tuple[GameWindow, ...]:
        return (self.window,)


class UnusedCaptureProvider:
    def capture_client(self, _window: GameWindow):
        raise AssertionError("the focused runner owns translation")


class FakeSelectorInputSource:
    def __init__(self) -> None:
        self.handler = None
        self.activation_handlers = []
        self.closed = False
        self.close_threads: list[int] = []

    def start(self) -> None:
        return None

    def activate(self, handler) -> None:
        assert self.handler is None
        self.handler = handler
        self.activation_handlers.append(handler)

    def deactivate(self) -> None:
        self.handler = None

    def close(self) -> None:
        self.close_threads.append(get_ident())
        self.closed = True
        self.deactivate()

    def emit(self, value: RegionSelectorInput) -> None:
        handler = self.handler
        assert handler is not None
        handler(value)


def _capabilities() -> CapabilityReport:
    available = Availability(CapabilityState.AVAILABLE)
    return CapabilityReport(available, available, available, available)


def _window() -> GameWindow:
    return GameWindow(
        window_id=1010,
        process_id=2020,
        process_name="Game.exe",
        window_class="Game Window",
        title="Phase 10 Game",
        client_x=100,
        client_y=200,
        client_width=1280,
        client_height=720,
        minimized=False,
        dpi=96,
    )


def _region(
    region_id: str,
    name: str,
    *,
    enabled: bool = True,
    additional: bool = False,
) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.2, 0.8, 0.2),
        enabled=enabled,
        is_additional_target=additional,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game Window", "Phase 10 Game"),
        default_region_id=DEFAULT_ID,
        regions=(
            _region(DEFAULT_ID, "Default"),
            _region(ADDITIONAL_ID, "Additional", additional=True),
            _region(OTHER_ID, "Other"),
            _region(DISABLED_ID, "Disabled", enabled=False),
        ),
        created_at=now,
        updated_at=now,
    )


def _configuration(
    profile: GameProfile,
    *,
    help_chord: HotkeyChord | None = None,
) -> HotkeyConfiguration:
    global_bindings = tuple(
        replace(binding, chord=help_chord)
        if binding.action is HotkeyAction.SHOW_SHORTCUT_HELP
        and help_chord is not None
        else binding
        for binding in DEFAULT_GLOBAL_HOTKEY_BINDINGS
    )
    profile_bindings = (
        HotkeyBinding(
            id=DIRECT_BINDING_ID,
            game_profile_id=profile.id,
            region_id=OTHER_ID,
            action=HotkeyAction.TRANSLATE_REGION,
            chord=HotkeyChord("F9"),
        ),
    )
    return HotkeyConfiguration(
        global_bindings=global_bindings,
        profile_bindings=profile_bindings,
        effective=resolve_effective_hotkeys(
            global_bindings,
            profile,
            profile_bindings,
        ),
    )


def _result(region_id: str) -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=TranslationCorrelation(
            request_id=f"phase10-{region_id}",
            capture_group_id="phase10-capture",
            session_id="phase10-session",
            stage=TranslationStage.STAGE_1,
            regions=(RegionSentenceCorrelation(region_id, "sentence"),),
        ),
        source_text="Choose your path.",
        translation="길을 선택해라.",
        mean_confidence=0.98,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=30,
            stage1_first_preview_ms=40,
            stage1_ai_ms=60,
            total_stage1_ms=80,
        ),
    )


def _build_presenter(
    qtbot,
    *,
    default_runner=None,
    region_runner=None,
    selector_input_available: bool = True,
    auxiliary_overlays_available: bool = True,
) -> tuple[
    MainWindow,
    MainPresenter,
    MutableCatalog,
    FakeSelectorInputSource,
    GameProfile,
]:
    profile = _profile()
    source = FakeSelectorInputSource()
    window = MainWindow(_capabilities(), minimize_to_tray=False)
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
            model="phase10-test",
        ),
        run_default_translation=default_runner or (
            lambda *_args: _result(DEFAULT_ID)
        ),
        run_region_translation=region_runner or (
            lambda _window, region, *_args: _result(region.id)
        ),
        region_selector_input=source if selector_input_available else None,
        auxiliary_overlays_available=auxiliary_overlays_available,
        active_profile=profile,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.configure_hotkeys(
        _configuration(profile),
        lambda _profile_id, _bindings: _configuration(profile),
    )
    qtbot.waitUntil(
        lambda: presenter._tracker.current is not None
        and presenter._active_task is None
    )
    return window, presenter, catalog, source, profile


def _wait_for_region_batch(qtbot, presenter: MainPresenter, calls, count: int) -> None:
    qtbot.waitUntil(
        lambda: len(calls) == count
        and presenter._active_task is None
        and presenter._pending_hotkey is None
        and not presenter._translation_batch
    )


def test_selector_quick_actions_and_hotkeys_execute_region_batches(qtbot) -> None:
    calls: list[tuple[str, int]] = []

    def run_region(_window, region, _cancelled, is_current, _preview_sink):
        assert is_current()
        calls.append((region.id, get_ident()))
        return _result(region.id)

    window, presenter, _catalog, source, _profile_value = _build_presenter(
        qtbot,
        region_runner=run_region,
    )

    presenter.open_region_selector()
    source.emit(RegionSelectorInput.NUMBER_2)
    _wait_for_region_batch(qtbot, presenter, calls, 1)

    presenter.open_region_selector()
    source.emit(RegionSelectorInput.SHIFT)
    _wait_for_region_batch(qtbot, presenter, calls, 2)

    presenter.open_region_selector()
    source.emit(RegionSelectorInput.CONTROL)
    _wait_for_region_batch(qtbot, presenter, calls, 4)

    presenter.dispatch_hotkey(
        HotkeyInvocation(HotkeyAction.TRANSLATE_ALL_ENABLED)
    )
    _wait_for_region_batch(qtbot, presenter, calls, 7)

    presenter.dispatch_hotkey(
        HotkeyInvocation(HotkeyAction.TRANSLATE_REGION, OTHER_ID)
    )
    _wait_for_region_batch(qtbot, presenter, calls, 8)

    assert [region_id for region_id, _thread_id in calls] == [
        ADDITIONAL_ID,
        DEFAULT_ID,
        DEFAULT_ID,
        ADDITIONAL_ID,
        DEFAULT_ID,
        ADDITIONAL_ID,
        OTHER_ID,
        OTHER_ID,
    ]
    assert all(thread_id != get_ident() for _region_id, thread_id in calls)
    assert "번역 완료" in window.translation_status_label.text()
    presenter.close()
    presenter.close_region_selector_input()


def test_ui_only_hotkeys_preserve_active_task_and_pending_translation(qtbot) -> None:
    default_started = Event()
    release_default = Event()
    region_calls: list[str] = []

    def run_default(_window, _cancelled, _current, _preview_sink):
        default_started.set()
        assert release_default.wait(timeout=1)
        return _result(DEFAULT_ID)

    def run_region(_window, region, _cancelled, _current, _preview_sink):
        region_calls.append(region.id)
        return _result(region.id)

    window, presenter, _catalog, _source, _profile_value = _build_presenter(
        qtbot,
        default_runner=run_default,
        region_runner=run_region,
    )
    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.TRANSLATE_DEFAULT))
    qtbot.waitUntil(default_started.is_set)

    pending = HotkeyInvocation(HotkeyAction.TRANSLATE_ALL_ENABLED)
    presenter.dispatch_hotkey(pending)
    active_task = presenter._active_task
    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.OPEN_REGION_SELECTOR))
    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.SHOW_SHORTCUT_HELP))

    assert presenter._active_task is active_task
    assert presenter._pending_hotkey == pending
    assert window.region_selector_overlay.isVisible()
    assert window.shortcut_help_overlay.isVisible()

    release_default.set()
    _wait_for_region_batch(qtbot, presenter, region_calls, 3)
    assert region_calls == [DEFAULT_ID, ADDITIONAL_ID, OTHER_ID]
    presenter.close()
    presenter.close_region_selector_input()


@pytest.mark.parametrize(
    "changes",
    [
        {"window_id": 1011},
        {"process_id": 2021},
        {"client_x": 101},
        {"client_y": 201},
        {"client_width": 1279},
        {"client_height": 719},
        {"dpi": 144},
        {"minimized": True},
    ],
)
def test_selector_rejects_changed_window_target_at_selection(
    qtbot,
    changes,
) -> None:
    calls: list[str] = []
    window, presenter, catalog, source, _profile_value = _build_presenter(
        qtbot,
        region_runner=lambda _window, region, *_args: (
            calls.append(region.id),
            _result(region.id),
        )[1],
    )
    presenter.open_region_selector()
    catalog.window = replace(catalog.window, **changes)
    presenter._tracker.refresh()

    source.emit(RegionSelectorInput.NUMBER_2)
    qtbot.waitUntil(
        lambda: "바뀌어 이전 선택을 취소" in window.selector_status_label.text()
    )
    assert calls == []
    presenter.close()
    presenter.close_region_selector_input()


def test_selector_rejects_profile_revision_and_disabled_region(qtbot) -> None:
    calls: list[str] = []
    window, presenter, _catalog, source, profile = _build_presenter(
        qtbot,
        region_runner=lambda _window, region, *_args: (
            calls.append(region.id),
            _result(region.id),
        )[1],
    )
    presenter.open_region_selector()
    revised = replace(
        profile,
        regions=tuple(
            replace(region, enabled=False)
            if region.id == ADDITIONAL_ID
            else region
            for region in profile.regions
        ),
        updated_at=profile.updated_at + timedelta(seconds=1),
    )
    presenter._active_profile = revised
    window.set_active_profile(revised)

    source.emit(RegionSelectorInput.NUMBER_2)
    qtbot.waitUntil(
        lambda: "바뀌어 이전 선택을 취소" in window.selector_status_label.text()
    )
    assert calls == []
    presenter.close()
    presenter.close_region_selector_input()


def test_pending_selector_request_is_revalidated_when_translation_drains(
    qtbot,
) -> None:
    default_started = Event()
    release_default = Event()
    region_calls: list[str] = []

    def run_default(_window, _cancelled, _current, _preview_sink):
        default_started.set()
        assert release_default.wait(timeout=1)
        return _result(DEFAULT_ID)

    window, presenter, _catalog, source, profile = _build_presenter(
        qtbot,
        default_runner=run_default,
        region_runner=lambda _window, region, *_args: (
            region_calls.append(region.id),
            _result(region.id),
        )[1],
    )
    presenter.dispatch_hotkey(HotkeyInvocation(HotkeyAction.TRANSLATE_DEFAULT))
    qtbot.waitUntil(default_started.is_set)
    presenter.open_region_selector()
    source.emit(RegionSelectorInput.NUMBER_2)
    qtbot.waitUntil(lambda: presenter._pending_hotkey is not None)

    revised = replace(
        profile,
        regions=tuple(
            replace(region, enabled=False)
            if region.id == ADDITIONAL_ID
            else region
            for region in profile.regions
        ),
        updated_at=profile.updated_at + timedelta(seconds=1),
    )
    presenter._active_profile = revised
    window.set_active_profile(revised)
    release_default.set()

    qtbot.waitUntil(
        lambda: presenter._active_task is None
        and presenter._pending_hotkey is None
    )
    assert region_calls == []
    assert "바뀌어 영역 번역 요청을 취소" in window.translation_status_label.text()
    presenter.close()
    presenter.close_region_selector_input()


def test_visible_shortcut_help_refreshes_from_effective_registry(qtbot) -> None:
    window, presenter, _catalog, _source, profile = _build_presenter(qtbot)
    presenter.show_shortcut_help()
    qtbot.waitUntil(window.shortcut_help_overlay.isVisible)
    assert any(
        label.text().startswith("Ctrl+Shift+H  ·")
        for label in window.shortcut_help_overlay.findChildren(QLabel)
    )

    updated = _configuration(profile, help_chord=HotkeyChord("F8"))
    presenter.configure_hotkeys(
        updated,
        lambda _profile_id, _bindings: updated,
    )
    qtbot.waitUntil(
        lambda: any(
            label.text().startswith("F8  ·")
            for label in window.shortcut_help_overlay.findChildren(QLabel)
        )
    )
    assert window.shortcut_help_overlay.isVisible()
    presenter.close()
    presenter.close_region_selector_input()


def test_shortcut_help_remains_available_when_selector_input_is_unavailable(
    qtbot,
) -> None:
    window, presenter, _catalog, _source, _profile_value = _build_presenter(
        qtbot,
        selector_input_available=False,
    )

    assert not window.region_selector_button.isEnabled()
    assert window.shortcut_help_button.isEnabled()
    presenter.show_shortcut_help()
    qtbot.waitUntil(window.shortcut_help_overlay.isVisible)
    presenter.open_region_selector()

    assert window.region_selector_overlay.snapshot is None
    assert "사용할 수 없습니다" in window.selector_status_label.text()
    presenter.close()


def test_auxiliary_overlays_fail_closed_without_native_style(qtbot) -> None:
    window, presenter, _catalog, _source, _profile_value = _build_presenter(
        qtbot,
        auxiliary_overlays_available=False,
    )

    assert not window.region_selector_button.isEnabled()
    assert not window.shortcut_help_button.isEnabled()
    presenter.open_region_selector()
    presenter.show_shortcut_help()

    assert window.region_selector_overlay.snapshot is None
    assert not window.shortcut_help_overlay.isVisible()
    assert "사용할 수 없습니다" in window.selector_status_label.text()
    presenter.close()
    presenter.close_region_selector_input()
