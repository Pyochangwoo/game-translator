from dataclasses import replace
from datetime import UTC, datetime
from threading import Event

import pytest
from PySide6.QtCore import QPoint, Qt

from game_translator.application.auto_translation import (
    AutoDialogueDecision,
    AutoDialogueEvent,
    AutoDialogueTarget,
    DetectedRegionText,
)
from game_translator.application.source_visual import SourceVisualSnapshot
from game_translator.application.use_cases import (
    CaptureGameRegion,
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
    ProfileRegionTranslation,
    ProfileTranslationResult,
    ProfileTranslationStatus,
    TrackGameWindow,
)
from game_translator.domain.auto_translation import AutoTranslationSettings
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    CapturedFrame,
    GameWindow,
    NormalizedRect,
    PixelRect,
    RegionType,
)
from game_translator.domain.ocr import OcrBounds, OcrRecognitionOptions
from game_translator.domain.overlay import OverlayMode, OverlaySettings
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.text_source import TextSourceKind
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.config import AiProviderMode, AiSettings
from game_translator.presentation.qt.main_presenter import (
    MainPresenter,
    _TaskTranslationPreviewSink,
)
from game_translator.presentation.qt.main_window import MainWindow
from game_translator.presentation.qt.profile_editor_dialog import (
    ProfileScreenRegionEditRequest,
)


class _Catalog:
    def __init__(self, window: GameWindow) -> None:
        self.window = window

    def list_visible(self) -> tuple[GameWindow, ...]:
        return (self.window,)


class _UnusedCapture:
    def capture_client(self, _window):
        raise AssertionError("automatic pre-acquired text bypasses capture")


def _window() -> GameWindow:
    return GameWindow(
        window_id=901,
        process_id=902,
        process_name="game.exe",
        window_class="GameWindow",
        title="Game",
        client_x=20,
        client_y=30,
        client_width=640,
        client_height=360,
        minimized=False,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id="22222222-2222-4222-8222-222222222222",
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id="11111111-1111-4111-8111-111111111111",
        game_id="33333333-3333-4333-8333-333333333333",
        game_name="Game",
        name="Automatic",
        matcher=WindowMatcher("game.exe", "GameWindow", "Game"),
        default_region_id=region.id,
        regions=(region,),
        created_at=now,
        updated_at=now,
        auto_translation=AutoTranslationSettings(enabled=True),
    )


def _capabilities() -> CapabilityReport:
    available = Availability(CapabilityState.AVAILABLE)
    return CapabilityReport(available, available, available, available)


class _FakeOverlayStyle:
    def __init__(self) -> None:
        self.applied: list[tuple[int, bool]] = []
        self.shown: list[int] = []

    def apply(self, window_id: int, *, click_through: bool) -> None:
        self.applied.append((window_id, click_through))

    def show_no_activate(self, window_id: int) -> None:
        self.shown.append(window_id)


def _overlay_settings(profile: GameProfile) -> OverlaySettings:
    return OverlaySettings(
        id="44444444-4444-4444-8444-444444444444",
        profile_id=profile.id,
        mode=OverlayMode.VISIBLE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
    )


def _visual_snapshot() -> SourceVisualSnapshot:
    width = 512
    height = 108
    return SourceVisualSnapshot(
        background=CapturedFrame(
            width=width,
            height=height,
            stride=width * 4,
            data=b"\x20\x40\x80\xff" * width * height,
            capture_ms=2,
        ),
        pixel_rect=PixelRect(64, 216, width, height),
        content_bounds=OcrBounds(20, 18, 250, 60),
        cleanup_ms=1,
    )


def _auto_event(
    profile: GameProfile,
    game_window: GameWindow,
    decision: AutoDialogueDecision,
    generation: int,
    *,
    epoch: int = 1,
) -> AutoDialogueEvent:
    detected = (
        DetectedRegionText(
            f"Dialogue generation {generation}.",
            TextSourceKind.SCREEN_OCR,
            mean_confidence=0.95,
            visual_snapshot=_visual_snapshot(),
        )
        if decision is AutoDialogueDecision.READY
        else None
    )
    return AutoDialogueEvent(
        decision,
        AutoDialogueTarget(profile, game_window, profile.default_region),
        generation,
        detected,
        epoch,
    )


def _inplace_presenter(qtbot, *, runner_gate: Event | None = None):
    profile = _profile()
    game_window = _window()
    catalog = _Catalog(game_window)
    toggle_calls: list[bool] = []
    runner_calls: list[DetectedRegionText] = []

    def auto_runner(
        _window_value,
        profile_value,
        detected,
        _is_cancelled,
        _is_current,
        progress,
    ):
        runner_calls.append(detected)
        if runner_gate is not None:
            runner_gate.wait(1.0)
        ordinal = len(runner_calls)
        capture_group_id = f"group-inplace-{ordinal}"
        correlation = TranslationCorrelation(
            request_id=f"request-inplace-{ordinal}",
            capture_group_id=capture_group_id,
            session_id="session-inplace",
            stage=TranslationStage.STAGE_1,
            regions=(
                RegionSentenceCorrelation(
                    profile_value.default_region_id,
                    f"sentence-inplace-{ordinal}",
                ),
            ),
        )
        result = DefaultRegionTranslationResult(
            status=DefaultRegionTranslationStatus.SUCCEEDED,
            correlation=correlation,
            source_text=detected.text,
            translation=f"대사 번역 {ordinal}",
            mean_confidence=detected.mean_confidence,
            glossary_selection=None,
            timings=DefaultRegionTranslationTimings(
                stage1_first_token_ms=10,
                stage1_ai_ms=20,
                total_stage1_ms=30,
            ),
            resolved_text_source=detected.resolved_text_source,
            visual_snapshot=detected.visual_snapshot,
        )
        progress.started(capture_group_id)
        progress.commit(profile_value.default_region, result)
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            capture_group_id,
            (ProfileRegionTranslation(profile_value.default_region, result),),
            30,
        )

    window = MainWindow(
        _capabilities(),
        minimize_to_tray=False,
        overlay_style_adapter=_FakeOverlayStyle(),
    )
    qtbot.addWidget(window)
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(_UnusedCapture()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="test",
        ),
        run_profile_translation=lambda *_args: None,  # type: ignore[arg-type]
        run_auto_translation=auto_runner,
        set_inplace_translation_enabled=toggle_calls.append,
        active_profile=profile,
        initial_overlay_settings=_overlay_settings(profile),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    qtbot.waitUntil(
        lambda: presenter._tracker.current == game_window
        and presenter._active_task is None
    )
    qtbot.waitUntil(window.inplace_translation_toggle.isEnabled)
    return window, presenter, catalog, profile, game_window, toggle_calls, runner_calls


def test_ready_auto_event_runs_once_with_preacquired_text(qtbot) -> None:
    profile = _profile()
    game_window = _window()
    configure_calls = []
    detected_calls = []

    def auto_runner(
        _window_value,
        profile_value,
        detected,
        _is_cancelled,
        _is_current,
        progress,
    ):
        detected_calls.append(detected)
        correlation = TranslationCorrelation(
            request_id="request-auto",
            capture_group_id="group-auto",
            session_id="session-auto",
            stage=TranslationStage.STAGE_1,
            regions=(
                RegionSentenceCorrelation(
                    profile_value.default_region_id,
                    "sentence-auto",
                ),
            ),
        )
        result = DefaultRegionTranslationResult(
            status=DefaultRegionTranslationStatus.SUCCEEDED,
            correlation=correlation,
            source_text=detected.text,
            translation="문이 열려 있다.",
            mean_confidence=detected.mean_confidence,
            glossary_selection=None,
            timings=DefaultRegionTranslationTimings(
                stage1_first_token_ms=10,
                stage1_ai_ms=20,
                total_stage1_ms=30,
            ),
        )
        progress.started("group-auto")
        progress.commit(profile_value.default_region, result)
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            "group-auto",
            (ProfileRegionTranslation(profile_value.default_region, result),),
            30,
        )

    window = MainWindow(_capabilities(), minimize_to_tray=False)
    qtbot.addWidget(window)
    presenter = MainPresenter(
        window,
        TrackGameWindow(_Catalog(game_window)),
        CaptureGameRegion(_UnusedCapture()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="test",
        ),
        run_profile_translation=lambda *_args: None,  # type: ignore[arg-type]
        run_auto_translation=auto_runner,
        configure_auto_translation=lambda profile_value, window_value: (
            configure_calls.append((profile_value, window_value))
        ),
        active_profile=profile,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    qtbot.waitUntil(
        lambda: presenter._tracker.current == game_window
        and presenter._active_task is None
    )

    detected = DetectedRegionText(
        "The gate is open.",
        TextSourceKind.SCREEN_OCR,
        mean_confidence=0.94,
    )
    presenter.accept_auto_dialogue(
        AutoDialogueEvent(
            AutoDialogueDecision.READY,
            AutoDialogueTarget(profile, game_window, profile.default_region),
            1,
            detected,
        )
    )

    qtbot.waitUntil(lambda: bool(detected_calls))
    qtbot.wait(200)
    assert "다음 대사 감시 중" in window.auto_translation_status_label.text(), (
        window.translation_status_label.text(),
        presenter._active_operation,
        presenter._active_task,
    )
    assert detected_calls == [detected]
    assert "다음 대사 감시 중" in window.auto_translation_status_label.text()
    assert any(call == (profile, game_window) for call in configure_calls)
    presenter.close()


def test_profile_revision_change_rejects_late_automatic_event(qtbot) -> None:
    profile = _profile()
    game_window = _window()
    calls = []
    window = MainWindow(_capabilities(), minimize_to_tray=False)
    qtbot.addWidget(window)
    presenter = MainPresenter(
        window,
        TrackGameWindow(_Catalog(game_window)),
        CaptureGameRegion(_UnusedCapture()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="test",
        ),
        run_profile_translation=lambda *_args: None,  # type: ignore[arg-type]
        run_auto_translation=lambda *_args: calls.append(1),  # type: ignore[arg-type]
        active_profile=replace(
            profile,
            updated_at=profile.updated_at.replace(microsecond=1),
        ),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    qtbot.waitUntil(lambda: presenter._active_task is None)

    presenter.accept_auto_dialogue(
        AutoDialogueEvent(
            AutoDialogueDecision.READY,
            AutoDialogueTarget(profile, game_window, profile.default_region),
            1,
            DetectedRegionText("Run!", TextSourceKind.MELONDS_GDB),
        )
    )
    qtbot.wait(80)
    assert calls == []
    presenter.close()


def test_live_screen_region_editor_applies_rect_to_current_profile_draft(
    qtbot,
    monkeypatch,
) -> None:
    profile = _profile()
    game_window = _window()
    configure_calls = []
    window = MainWindow(_capabilities(), minimize_to_tray=False)
    qtbot.addWidget(window)
    presenter = MainPresenter(
        window,
        TrackGameWindow(_Catalog(game_window)),
        CaptureGameRegion(_UnusedCapture()),
        configure_auto_translation=lambda profile_value, window_value: (
            configure_calls.append((profile_value, window_value))
        ),
        active_profile=profile,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    qtbot.waitUntil(
        lambda: presenter._tracker.current == game_window
        and presenter._active_task is None
    )
    dialog = window.profile_editor_dialog
    dialog.load_profile(
        profile,
        CapturedFrame(
            width=4,
            height=4,
            stride=16,
            data=b"\x20\x40\x80\xff" * 16,
            capture_ms=1,
        ),
        persisted=True,
    )
    monkeypatch.setattr(dialog, "show", lambda: None)
    monkeypatch.setattr(dialog, "raise_", lambda: None)
    monkeypatch.setattr(dialog, "activateWindow", lambda: None)

    presenter.open_screen_region_editor(
        ProfileScreenRegionEditRequest(
            profile.id,
            profile.updated_at,
            profile.default_region_id,
            profile.default_region.rect,
        )
    )
    assert window.screen_region_editor.isVisible()
    assert configure_calls[-1] == (None, None)

    qtbot.mousePress(
        window.screen_region_editor,
        Qt.MouseButton.LeftButton,
        pos=QPoint(20, 20),
    )
    qtbot.mouseMove(window.screen_region_editor, QPoint(620, 180))
    qtbot.mouseRelease(
        window.screen_region_editor,
        Qt.MouseButton.LeftButton,
        pos=QPoint(620, 180),
    )
    updated = window.screen_region_editor.selected_rect
    assert updated is not None
    qtbot.keyClick(window.screen_region_editor, Qt.Key.Key_Return)
    assert dialog.build_profile_snapshot().default_region.rect == updated
    presenter.close()


def test_inplace_toggle_and_ready_snapshot_replace_the_card(qtbot) -> None:
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        toggle_calls,
        runner_calls,
    ) = _inplace_presenter(qtbot)

    qtbot.mouseClick(
        window.inplace_translation_toggle,
        Qt.MouseButton.LeftButton,
    )
    assert toggle_calls == [True]
    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
    )

    qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert len(runner_calls) == 1
    assert window.inplace_translation_overlay.translation == "대사 번역 1"
    assert window.inplace_translation_overlay.geometry().getRect() == (
        84,
        246,
        512,
        108,
    )
    assert window.translation_overlay.view is None
    assert not window.translation_overlay.isVisible()
    presenter.close()


def test_visual_invalidation_keeps_translation_and_restores_card(qtbot) -> None:
    runner_gate = Event()
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        _toggle_calls,
        runner_calls,
    ) = _inplace_presenter(qtbot, runner_gate=runner_gate)
    try:
        window.inplace_translation_toggle.click()
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
        )
        qtbot.waitUntil(
            lambda: bool(runner_calls) and presenter._active_task is not None
        )
        active_task = presenter._active_task
        assert active_task is not None

        presenter.accept_auto_dialogue(
            _auto_event(
                profile,
                game_window,
                AutoDialogueDecision.VISUAL_INVALIDATED,
                1,
            )
        )

        assert not active_task._cancelled.is_set()
        assert not window.inplace_translation_overlay.isVisible()
        runner_gate.set()
        qtbot.waitUntil(lambda: presenter._active_task is None)
        assert not window.inplace_translation_overlay.isVisible()
        assert window.translation_overlay.view is not None
        assert window.translation_overlay.isVisible()
    finally:
        runner_gate.set()
        presenter.close()


def test_changing_preserves_confirmed_card_and_cleared_removes_every_surface(
    qtbot,
) -> None:
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        _toggle_calls,
        runner_calls,
    ) = _inplace_presenter(qtbot)
    window.inplace_translation_toggle.click()
    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
    )
    qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
    qtbot.waitUntil(lambda: presenter._active_task is None)

    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.CHANGING, 2)
    )
    assert not window.inplace_translation_overlay.isVisible()
    assert window.translation_overlay.isVisible()
    assert window.translation_overlay.view is not None
    assert window.translation_overlay.view.cards[0].translation == "대사 번역 1"

    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.READY, 3)
    )
    qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert len(runner_calls) == 2

    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.CHANGING, 2)
    )
    assert window.inplace_translation_overlay.isVisible()
    assert len(runner_calls) == 2

    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.CLEARED, 4)
    )
    assert not window.inplace_translation_overlay.isVisible()
    assert not window.translation_overlay.isVisible()
    assert window.translation_overlay.view is None
    presenter.close()


def test_cleared_keeps_empty_edit_shell_for_the_current_live_target(qtbot) -> None:
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        _toggle_calls,
        _runner_calls,
    ) = _inplace_presenter(qtbot)
    try:
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
        )
        qtbot.waitUntil(lambda: presenter._active_task is None)
        presenter.toggle_overlay_editing()
        assert presenter._overlay_settings is not None
        assert presenter._overlay_settings.mode is OverlayMode.EDITING

        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.CLEARED, 2)
        )

        view = window.translation_overlay.view
        assert view is not None
        assert view.cards == ()
        assert view.settings.mode is OverlayMode.EDITING
        assert window.translation_overlay.isVisible()
        assert window.translation_overlay.property("editingAffordance") is True
        assert not window.translation_overlay.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents
        )
        assert not window.inplace_translation_overlay.isVisible()
    finally:
        presenter.close()


def test_ready_keeps_previous_confirmed_card_until_new_final_is_available(
    qtbot,
) -> None:
    runner_gate = Event()
    runner_gate.set()
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        _toggle_calls,
        runner_calls,
    ) = _inplace_presenter(qtbot, runner_gate=runner_gate)
    try:
        window.inplace_translation_toggle.click()
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
        )
        qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
        qtbot.waitUntil(lambda: presenter._active_task is None)

        runner_gate.clear()
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.CHANGING, 2)
        )
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.READY, 3)
        )
        qtbot.waitUntil(lambda: presenter._active_task is not None)

        assert not window.inplace_translation_overlay.isVisible()
        assert window.translation_overlay.view is not None
        assert window.translation_overlay.view.cards[0].translation == "대사 번역 1"

        runner_gate.set()
        qtbot.waitUntil(lambda: presenter._active_task is None)
        qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
        assert len(runner_calls) == 2
        assert window.inplace_translation_overlay.translation == "대사 번역 2"
    finally:
        runner_gate.set()
        presenter.close()


def test_task_preview_sink_limits_updates_to_latest_value_every_fifty_ms() -> None:
    correlation = TranslationCorrelation(
        request_id="preview-request",
        capture_group_id="preview-group",
        session_id="preview-session",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("dialogue", "sentence"),),
    )
    previews = tuple(
        DefaultRegionTranslationPreview(
            correlation,
            "Source",
            translation,
            1,
        )
        for translation in ("가", "가나", "가나다", "가나다라")
    )
    emitted: list[object] = []
    clock = iter((0.0, 0.01, 0.049, 0.05)).__next__
    sink = _TaskTranslationPreviewSink(emitted.append, clock=clock)

    for preview in previews:
        sink.update(preview)

    assert emitted == [previews[0], previews[-1]]


@pytest.mark.parametrize(
    "geometry_change",
    (
        {"client_x": 40},
        {"client_width": 800},
        {"dpi": 144},
    ),
)
def test_live_window_geometry_change_clears_previous_overlay_lineage(
    qtbot,
    geometry_change,
) -> None:
    (
        window,
        presenter,
        catalog,
        profile,
        game_window,
        _toggle_calls,
        _runner_calls,
    ) = _inplace_presenter(qtbot)
    window.inplace_translation_toggle.click()
    presenter.accept_auto_dialogue(
        _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
    )
    qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert presenter._overlay_confirmed_cards
    pending = _auto_event(
        profile,
        game_window,
        AutoDialogueDecision.READY,
        2,
    )
    presenter._pending_auto_dialogue = pending
    presenter._auto_generation_target_key = presenter._auto_target_key(pending)
    presenter._latest_auto_generation = 2
    presenter._last_ready_auto_generation = 2

    moved = replace(game_window, **geometry_change)
    catalog.window = moved
    presenter.refresh_connection()

    qtbot.waitUntil(
        lambda: presenter._tracker.current == moved
        and presenter._active_task is None
    )
    assert not window.inplace_translation_overlay.isVisible()
    assert window.translation_overlay.view is None
    assert presenter._overlay_confirmed_cards == {}
    assert presenter._overlay_preview_cards == {}
    assert presenter._pending_auto_dialogue is None
    assert presenter._auto_generation_target_key is None
    assert presenter._latest_auto_generation is None
    assert presenter._last_ready_auto_generation is None
    presenter.close()


@pytest.mark.parametrize(
    "identity_change",
    (
        {"window_id": 1901},
        {"process_id": 1902},
    ),
)
def test_hwnd_or_pid_change_never_reuses_previous_overlay_lineage(
    qtbot,
    identity_change,
) -> None:
    (
        window,
        presenter,
        catalog,
        profile,
        game_window,
        _toggle_calls,
        _runner_calls,
    ) = _inplace_presenter(qtbot)
    try:
        window.inplace_translation_toggle.click()
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
        )
        qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
        qtbot.waitUntil(lambda: presenter._active_task is None)
        assert presenter._overlay_confirmed_cards

        pending = _auto_event(
            profile,
            game_window,
            AutoDialogueDecision.READY,
            2,
        )
        presenter._pending_auto_dialogue = pending
        presenter._auto_generation_target_key = presenter._auto_target_key(pending)
        presenter._latest_auto_generation = 2
        presenter._last_ready_auto_generation = 2
        replacement = replace(game_window, **identity_change)
        catalog.window = replacement

        presenter.refresh_connection()

        qtbot.waitUntil(
            lambda: presenter._tracker.current == replacement
            and presenter._active_task is None
        )
        assert not window.inplace_translation_overlay.isVisible()
        assert window.translation_overlay.view is None
        assert presenter._overlay_confirmed_cards == {}
        assert presenter._overlay_preview_cards == {}
        assert presenter._pending_auto_dialogue is None
        assert presenter._auto_generation_target_key is None
        assert presenter._latest_auto_generation is None
        assert presenter._last_ready_auto_generation is None
    finally:
        presenter.close()


def test_recovered_same_target_rejects_queued_event_from_previous_epoch(qtbot) -> None:
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        _toggle_calls,
        runner_calls,
    ) = _inplace_presenter(qtbot)
    window.inplace_translation_toggle.click()
    presenter._expected_auto_epoch = 2

    presenter.accept_auto_dialogue(
        _auto_event(
            profile,
            game_window,
            AutoDialogueDecision.READY,
            99,
            epoch=1,
        )
    )
    qtbot.wait(80)
    assert runner_calls == []
    assert not window.inplace_translation_overlay.isVisible()

    presenter.accept_auto_dialogue(
        _auto_event(
            profile,
            game_window,
            AutoDialogueDecision.READY,
            1,
            epoch=2,
        )
    )
    qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
    assert len(runner_calls) == 1
    presenter.close()


def test_queued_failure_from_previous_task_cannot_clear_new_active_task(qtbot) -> None:
    (
        window,
        presenter,
        _catalog,
        profile,
        game_window,
        _toggle_calls,
        _runner_calls,
    ) = _inplace_presenter(qtbot)
    release_new_task = Event()
    try:
        window.inplace_translation_toggle.click()
        presenter.accept_auto_dialogue(
            _auto_event(profile, game_window, AutoDialogueDecision.READY, 1)
        )
        qtbot.waitUntil(window.inplace_translation_overlay.isVisible)
        qtbot.waitUntil(lambda: presenter._active_task is None)

        def fail_previous_task(
            _is_cancelled,
            _emit_progress,
        ):
            raise RuntimeError("previous task failed")

        presenter._start_task(
            fail_previous_task,
            task_kind="window",
            thread_name="previous-failing-task",
        )
        previous_task = presenter._active_task
        assert previous_task is not None
        assert previous_task.wait(1.0)

        def wait_in_new_task(
            _is_cancelled,
            _emit_progress,
        ):
            release_new_task.wait(1.0)
            return object()

        presenter._start_task(
            wait_in_new_task,
            task_kind="translation",
            thread_name="new-active-task",
        )
        new_task = presenter._active_task
        assert new_task is not None
        assert new_task is not previous_task

        # The previous failure is already queued for the Qt thread.  If its
        # sender identity is ignored, it clears this task and the live visual.
        qtbot.wait(50)

        assert presenter._active_task is new_task
        assert presenter._active_operation == "translation"
        assert window.inplace_translation_overlay.isVisible()
    finally:
        active_task = presenter._active_task
        if active_task is not None:
            active_task.cancel()
        release_new_task.set()
        presenter.close()
