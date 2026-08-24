from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox

from game_translator.application.use_cases import (
    CaptureGameRegion,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
    ProfileRegionTranslation,
    ProfileTranslationResult,
    ProfileTranslationScope,
    ProfileTranslationStatus,
    TrackGameWindow,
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
from game_translator.domain.overlay import OverlayMode, OverlaySettings
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.translation import (
    LearningItemKind,
    RegionSentenceCorrelation,
    Stage1Item,
    Stage1RegionResult,
    Stage1Result,
    Stage2Detail,
    Stage2Result,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.config import AiProviderMode, AiSettings
from game_translator.presentation.qt.main_presenter import MainPresenter
from game_translator.presentation.qt.main_window import MainWindow

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
DEFAULT_ID = "22222222-2222-4222-8222-222222222222"
ADDITIONAL_ID = "33333333-3333-4333-8333-333333333333"
OVERLAY_ID = "44444444-4444-4444-8444-444444444444"
ITEM_ID = "55555555-5555-4555-8555-555555555555"
GROUP_ID = "phase12-group"
SESSION_ID = "phase12-session"


class _Catalog:
    def __init__(self, window: GameWindow) -> None:
        self.window = window

    def list_visible(self) -> tuple[GameWindow, ...]:
        return (self.window,)


class _UnusedCaptureProvider:
    def capture_client(self, _window: GameWindow):
        raise AssertionError("the focused Profile runner owns capture")


def _capabilities() -> CapabilityReport:
    available = Availability(CapabilityState.AVAILABLE)
    return CapabilityReport(available, available, available, available)


def _window() -> GameWindow:
    return GameWindow(
        window_id=1201,
        process_id=1202,
        process_name="Game.exe",
        window_class="Game Window",
        title="Phase 12 Game",
        client_x=100,
        client_y=200,
        client_width=1280,
        client_height=720,
        minimized=False,
        dpi=144,
    )


def _region(region_id: str, name: str, *, additional: bool) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0.1, 0.6, 0.8, 0.25),
        enabled=True,
        is_additional_target=additional,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id="66666666-6666-4666-8666-666666666666",
        game_name="Game",
        name="Phase 12 Profile",
        matcher=WindowMatcher("Game.exe", "Game Window", "Phase 12 Game"),
        default_region_id=DEFAULT_ID,
        regions=(
            _region(DEFAULT_ID, "Dialogue", additional=False),
            _region(ADDITIONAL_ID, "Choice", additional=True),
        ),
        created_at=now,
        updated_at=now,
    )


def _fast_correlation(region_id: str, sentence_id: str) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id=f"fast-{region_id}",
        capture_group_id=GROUP_ID,
        session_id=SESSION_ID,
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation(region_id, sentence_id),),
    )


def _fast_result(region_id: str, sentence_id: str) -> DefaultRegionTranslationResult:
    return DefaultRegionTranslationResult(
        status=DefaultRegionTranslationStatus.SUCCEEDED,
        correlation=_fast_correlation(region_id, sentence_id),
        source_text="Take the lantern.",
        translation="등불을 가져가.",
        mean_confidence=0.98,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            stage1_first_token_ms=30,
            stage1_ai_ms=60,
            total_stage1_ms=80,
        ),
    )


def _structured_correlation(
    stage: TranslationStage,
    *,
    sentence_id: str = "sentence-default",
) -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id=f"structured-{stage.value}",
        capture_group_id=GROUP_ID,
        session_id=SESSION_ID,
        stage=stage,
        regions=(
            RegionSentenceCorrelation(
                DEFAULT_ID,
                sentence_id,
                (ITEM_ID,),
            ),
        ),
    )


def _stage1_result() -> Stage1Result:
    return Stage1Result(
        (
            Stage1RegionResult(
                DEFAULT_ID,
                "등불을 가져가.",
                (
                    Stage1Item(
                        ITEM_ID,
                        LearningItemKind.WORD,
                        "lantern",
                        "등불",
                    ),
                ),
            ),
        )
    )


def _stage2_result() -> Stage2Result:
    return Stage2Result(
        (
            Stage2Detail(
                ITEM_ID,
                "lantern",
                "휴대용 등불을 뜻한다.",
                (),
            ),
        )
    )


def _build_presenter(
    qtbot,
    runner,
    *,
    cancel_group=lambda: None,
    save_ai_settings=None,
    record_learning_item_selection=None,
):
    profile = _profile()
    game_window = _window()
    catalog = _Catalog(game_window)
    window = MainWindow(_capabilities(), minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(_UnusedCaptureProvider()),
        ai_settings=AiSettings(
            provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
            chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
            model="phase12-test",
        ),
        run_profile_translation=runner,
        cancel_profile_translation=cancel_group,
        save_ai_settings=save_ai_settings,
        record_learning_item_selection=record_learning_item_selection,
        active_profile=profile,
        initial_overlay_settings=OverlaySettings(
            id=OVERLAY_ID,
            profile_id=PROFILE_ID,
            mode=OverlayMode.VISIBLE,
            rect=NormalizedRect(0.1, 0.6, 0.8, 0.3),
        ),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    qtbot.waitUntil(
        lambda: presenter._tracker.current == game_window
        and presenter._active_task is None
    )
    return window, presenter, catalog, profile


def test_one_profile_task_commits_default_first_and_keeps_multiple_region_cards(
    qtbot,
) -> None:
    calls = []

    def runner(
        _window,
        profile,
        scope,
        selected_region_id,
        _cancelled,
        is_current,
        progress,
    ):
        calls.append((scope, selected_region_id))
        progress.started(GROUP_ID)
        assert is_current(GROUP_ID)
        completed = []
        for region, sentence_id in (
            (profile.default_region, "sentence-default"),
            (profile.region(ADDITIONAL_ID), "sentence-additional"),
        ):
            assert region is not None
            result = _fast_result(region.id, sentence_id)
            progress.commit(region, result)
            completed.append(ProfileRegionTranslation(region, result))
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            GROUP_ID,
            tuple(completed),
            10,
        )

    window, presenter, _catalog, _profile_value = _build_presenter(qtbot, runner)
    presenter._start_profile_translation(
        ProfileTranslationScope.DEFAULT_AND_ADDITIONAL,
        guard=presenter._current_region_guard(),
    )

    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert calls == [(ProfileTranslationScope.DEFAULT_AND_ADDITIONAL, None)]
    assert window.translation_overlay.view is not None
    assert [card.region_id for card in window.translation_overlay.view.cards] == [
        DEFAULT_ID,
        ADDITIONAL_ID,
    ]
    presenter.close()


def test_learning_events_buffer_until_fast_card_then_drain_stage1_before_stage2(
    qtbot,
) -> None:
    allow_fast_commit = Event()

    def runner(
        _window,
        profile,
        _scope,
        _selected_region_id,
        _cancelled,
        _is_current,
        progress,
    ):
        progress.started(GROUP_ID)
        assert allow_fast_commit.wait(2.0)
        result = _fast_result(DEFAULT_ID, "sentence-default")
        progress.commit(profile.default_region, result)
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            GROUP_ID,
            (ProfileRegionTranslation(profile.default_region, result),),
            10,
        )

    window, presenter, catalog, _profile_value = _build_presenter(qtbot, runner)
    presenter.translate_connected_game()
    qtbot.waitUntil(
        lambda: presenter._active_translation_capture_group_id == GROUP_ID
    )

    presenter.accept_enrichment_commit(
        _structured_correlation(TranslationStage.STAGE_2),
        _stage2_result(),
    )
    presenter.accept_enrichment_commit(
        _structured_correlation(TranslationStage.STAGE_1),
        _stage1_result(),
    )
    assert len(presenter._pending_enrichment_commits[DEFAULT_ID]) == 2

    allow_fast_commit.set()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    view = window.translation_overlay.view
    assert view is not None
    card = view.cards[0]
    assert [item.surface_text for item in card.stage1_items] == ["lantern"]
    assert [detail.explanation for detail in card.stage2_details] == [
        "휴대용 등불을 뜻한다."
    ]
    assert DEFAULT_ID not in presenter._pending_enrichment_commits

    before = card
    presenter.accept_enrichment_commit(
        replace(
            _structured_correlation(TranslationStage.STAGE_1),
            stage=TranslationStage.STAGE_2,
        ),
        _stage1_result(),
    )
    presenter.accept_enrichment_commit(
        _structured_correlation(
            TranslationStage.STAGE_1,
            sentence_id="stale-sentence",
        ),
        _stage1_result(),
    )
    assert window.translation_overlay.view.cards[0] == before

    catalog.window = replace(catalog.window, client_x=catalog.window.client_x + 1)
    presenter._tracker.refresh()
    presenter.accept_enrichment_commit(
        _structured_correlation(TranslationStage.STAGE_1),
        _stage1_result(),
    )
    assert window.translation_overlay.view.cards[0] == before
    presenter.close()


def test_learning_checkbox_queues_event_and_survives_stage2_for_same_lineage(
    qtbot,
) -> None:
    selections: list[tuple[str, bool]] = []

    def runner(
        _window,
        profile,
        _scope,
        _selected_region_id,
        _cancelled,
        _is_current,
        progress,
    ):
        progress.started(GROUP_ID)
        result = _fast_result(DEFAULT_ID, "sentence-default")
        progress.commit(profile.default_region, result)
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            GROUP_ID,
            (ProfileRegionTranslation(profile.default_region, result),),
            10,
        )

    window, presenter, _catalog, _profile_value = _build_presenter(
        qtbot,
        runner,
        record_learning_item_selection=lambda item_id, checked: (
            selections.append((item_id, checked)) or True
        ),
    )
    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    stage1_correlation = _structured_correlation(TranslationStage.STAGE_1)
    presenter.accept_enrichment_commit(stage1_correlation, _stage1_result())
    presenter.toggle_overlay_interaction()

    checkbox = window.translation_overlay.findChild(
        QCheckBox,
        "learningItemCheck",
    )
    assert checkbox is not None
    assert not checkbox.isChecked()
    assert ITEM_ID not in checkbox.text()
    qtbot.mouseClick(checkbox, Qt.MouseButton.LeftButton)

    card = presenter._overlay_confirmed_cards[DEFAULT_ID]
    assert card.marked_unknown_item_ids == frozenset((ITEM_ID,))
    assert selections == [(ITEM_ID, True)]

    stage2_correlation = _structured_correlation(TranslationStage.STAGE_2)
    presenter.accept_enrichment_commit(stage2_correlation, _stage2_result())
    card = presenter._overlay_confirmed_cards[DEFAULT_ID]
    assert card.marked_unknown_item_ids == frozenset((ITEM_ID,))
    checkbox = window.translation_overlay.findChild(
        QCheckBox,
        "learningItemCheck",
    )
    assert checkbox is not None and checkbox.isChecked()

    window.translation_overlay.learning_item_toggled.emit(
        stage1_correlation,
        DEFAULT_ID,
        ITEM_ID,
        False,
    )
    assert (
        presenter._overlay_confirmed_cards[DEFAULT_ID].marked_unknown_item_ids
        == frozenset((ITEM_ID,))
    )

    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert (
        presenter._overlay_confirmed_cards[DEFAULT_ID].marked_unknown_item_ids
        == frozenset()
    )

    presenter.close()
    assert presenter._overlay_confirmed_cards == {}


def test_new_profile_action_and_close_abort_the_latest_sealed_group(qtbot) -> None:
    cancellations = []

    def runner(
        _window,
        profile,
        _scope,
        _selected_region_id,
        _cancelled,
        _is_current,
        progress,
    ):
        progress.started(GROUP_ID)
        result = _fast_result(DEFAULT_ID, "sentence-default")
        progress.commit(profile.default_region, result)
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            GROUP_ID,
            (ProfileRegionTranslation(profile.default_region, result),),
            10,
        )

    _window_widget, presenter, _catalog, _profile_value = _build_presenter(
        qtbot,
        runner,
        cancel_group=lambda: cancellations.append(None),
    )
    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    count_after_first_action = len(cancellations)

    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    assert len(cancellations) == count_after_first_action + 1

    presenter.close()
    assert len(cancellations) == count_after_first_action + 2


def test_ai_settings_save_is_rejected_while_fast_profile_snapshot_is_active(
    qtbot,
) -> None:
    release = Event()
    saved = []
    cancellations = []

    def runner(
        _window,
        profile,
        _scope,
        _selected_region_id,
        _cancelled,
        _is_current,
        progress,
    ):
        progress.started(GROUP_ID)
        assert release.wait(2.0)
        result = _fast_result(DEFAULT_ID, "sentence-default")
        progress.commit(profile.default_region, result)
        return ProfileTranslationResult(
            ProfileTranslationStatus.SUCCEEDED,
            GROUP_ID,
            (ProfileRegionTranslation(profile.default_region, result),),
            10,
        )

    window, presenter, _catalog, _profile_value = _build_presenter(
        qtbot,
        runner,
        cancel_group=lambda: cancellations.append(None),
        save_ai_settings=saved.append,
    )
    presenter.translate_connected_game()
    qtbot.waitUntil(lambda: presenter._active_task is not None)
    cancel_count = len(cancellations)

    presenter.save_ai_server_settings()

    assert saved == []
    assert len(cancellations) == cancel_count
    assert "끝난 뒤" in window.ai_settings_dialog.status_label.text()
    release.set()
    qtbot.waitUntil(lambda: presenter._active_task is None)
    presenter.close()


def test_profile_revision_change_aborts_retained_group_but_same_snapshot_does_not(
    qtbot,
) -> None:
    cancellations = []

    def unused_runner(*_args):
        raise AssertionError("profile switching must not start translation")

    _window_widget, presenter, _catalog, profile = _build_presenter(
        qtbot,
        unused_runner,
        cancel_group=lambda: cancellations.append(None),
    )

    presenter._set_active_profile(profile)
    assert cancellations == []

    revised = replace(
        profile,
        updated_at=profile.updated_at + timedelta(seconds=1),
    )
    presenter._set_active_profile(revised)
    assert cancellations == [None]
    presenter.close()
