import threading
from dataclasses import replace
from datetime import datetime, timedelta
from time import monotonic

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPalette
from PySide6.QtWidgets import QMessageBox, QSizePolicy

from game_translator.application.use_cases import (
    AiConnectionProbeResult,
    AiConnectionProbeStatus,
    CaptureGameRegion,
    DefaultRegionTranslationPreview,
    DefaultRegionTranslationResult,
    DefaultRegionTranslationStatus,
    DefaultRegionTranslationTimings,
    ManageGameProfiles,
    TrackGameWindow,
)
from game_translator.domain.errors import CapabilityUnavailable, WindowMinimizedError
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    CapturedFrame,
    GameWindow,
)
from game_translator.domain.overlay import OverlayMode
from game_translator.domain.profile import GameProfile
from game_translator.domain.translation import (
    RegionSentenceCorrelation,
    TranslationCorrelation,
    TranslationStage,
)
from game_translator.infrastructure.config import AiProviderMode, AiSettings
from game_translator.presentation.qt.main_presenter import MainPresenter
from game_translator.presentation.qt.main_window import MainWindow


class FakeWindowCatalog:
    def __init__(self, windows: tuple[GameWindow, ...] = ()) -> None:
        self.windows = tuple(windows)
        self.calls = 0
        self.thread_ids: list[int] = []

    def list_visible(self) -> tuple[GameWindow, ...]:
        self.calls += 1
        self.thread_ids.append(threading.get_ident())
        return self.windows


class FakeCaptureProvider:
    def __init__(self, *, black: bool = False) -> None:
        self.black = black
        self.calls = 0
        self.thread_ids: list[int] = []

    def capture_client(self, window: GameWindow) -> CapturedFrame:
        self.calls += 1
        self.thread_ids.append(threading.get_ident())
        pixel = b"\x00\x00\x00\xff" if self.black else b"\x20\x80\xe0\xff"
        return CapturedFrame(
            width=4,
            height=3,
            stride=16,
            data=pixel * 12,
            capture_ms=4.25,
        )


def _external_ai_settings() -> AiSettings:
    return AiSettings(
        provider_mode=AiProviderMode.OPENAI_COMPATIBLE_EXTERNAL,
        chat_completions_url="http://127.0.0.1:18080/v1/chat/completions",
        model="wsl-test-model",
        timeout_seconds=5.0,
    )


def _successful_ai_probe() -> AiConnectionProbeResult:
    return AiConnectionProbeResult(
        status=AiConnectionProbeStatus.SUCCESS,
        transport_succeeded=True,
        first_delta_ms=125.0,
        stream_ms=480.0,
        validation_ms=2.5,
        total_ms=483.0,
        plain_validation_succeeded=True,
        delta_count=3,
    )


def _game_window(**overrides: object) -> GameWindow:
    values: dict[str, object] = {
        "window_id": 101,
        "process_id": 55,
        "process_name": "Game.exe",
        "window_class": "RGSS Player",
        "title": "Pokémon Insurgence",
        "client_x": 10,
        "client_y": 20,
        "client_width": 1280,
        "client_height": 720,
        "minimized": False,
        "dpi": 144,
    }
    values.update(overrides)
    return GameWindow(**values)  # type: ignore[arg-type]


def _translation_correlation() -> TranslationCorrelation:
    return TranslationCorrelation(
        request_id="phase6-request",
        capture_group_id="phase6-capture",
        session_id="phase6-session",
        stage=TranslationStage.STAGE_1,
        regions=(RegionSentenceCorrelation("phase6-full-client", "sentence-1"),),
    )


def _translation_result(
    status: DefaultRegionTranslationStatus,
    *,
    correlation: TranslationCorrelation | None = None,
) -> DefaultRegionTranslationResult:
    succeeded = status is DefaultRegionTranslationStatus.SUCCEEDED
    return DefaultRegionTranslationResult(
        status=status,
        correlation=correlation or _translation_correlation(),
        source_text="The lantern flickers." if succeeded else None,
        translation="등불이 깜빡인다." if succeeded else None,
        mean_confidence=0.96 if succeeded else None,
        glossary_selection=None,
        timings=DefaultRegionTranslationTimings(
            capture_ms=4,
            crop_ms=1,
            preprocess_ms=8,
            ocr_ms=120,
            model_load_ms=0,
            glossary_ms=0,
            stage1_first_token_ms=90 if succeeded else None,
            stage1_first_preview_ms=92 if succeeded else None,
            stage1_ai_ms=310 if succeeded else 0,
            validation_ms=1 if succeeded else 0,
            total_stage1_ms=445,
        ),
    )


def test_unavailable_native_features_disable_only_native_actions(qtbot) -> None:
    unavailable = Availability(CapabilityState.UNAVAILABLE, "Windows 기능을 사용할 수 없음")
    capabilities = CapabilityReport(unavailable, unavailable, unavailable, unavailable)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    assert not window.find_game_button.isEnabled()
    assert not window.capture_test_button.isEnabled()
    assert window.settings_button.isEnabled()
    assert "Windows 기능" in window.capability_label.text()


def test_main_features_are_grouped_into_five_tabs_without_duplicate_controls(
    qtbot,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)

    assert window.feature_tabs.count() == 5
    assert [
        window.feature_tabs.tabText(index)
        for index in range(window.feature_tabs.count())
    ] == [
        "번역 대상 창 연결·캡처",
        "번역·오버레이",
        "창별 번역 영역",
        "학습 기록",
        "AI·단축키 설정",
    ]

    connection_tab = window.feature_tabs.widget(0)
    translation_tab = window.feature_tabs.widget(1)
    regions_tab = window.feature_tabs.widget(2)
    learning_tab = window.feature_tabs.widget(3)
    settings_tab = window.feature_tabs.widget(4)
    assert window.find_game_button.parentWidget() is connection_tab
    assert window.capture_preview_label.parentWidget() is connection_tab
    assert window.translate_test_button.parentWidget() is translation_tab
    assert window.learning_dashboard is learning_tab
    assert window.translation_preview_label.parentWidget() is translation_tab
    assert window.profile_editor_button.parentWidget() is regions_tab
    assert window.settings_button.parentWidget() is settings_tab
    assert window.hotkey_settings_button.parentWidget() is settings_tab
    assert window.shortcut_help_button.parentWidget() is settings_tab
    assert "현재 창 Profile" in window.selector_status_label.text()
    assert "저장된 창 영역" in window.translation_scope_label.text()


def test_overlay_editing_guidance_distinguishes_card_and_inplace_surfaces(
    qtbot,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)

    window.set_overlay_available(True)
    assert window.overlay_edit_button.text() == "카드 번역창 위치·크기 조절"
    assert window.overlay_toggle_button.toolTip() == ""
    tooltip = window.overlay_edit_button.toolTip()
    assert "Ctrl+Alt+Shift+M" in tooltip
    assert "가운데 드래그" in tooltip
    assert "테두리·모서리" in tooltip
    assert "포인터는 게임으로 통과하지 않습니다" in tooltip

    window.set_overlay_mode(OverlayMode.EDITING)
    assert window.overlay_edit_button.text() == "카드 번역창 조절 끝내기"
    assert "가운데 드래그: 이동" in window.overlay_status_label.text()
    assert "테두리·모서리" in window.overlay_status_label.text()
    assert "포인터는 게임으로 통과하지 않습니다" in (
        window.overlay_status_label.text()
    )
    assert "기본 대사 영역" in window.inplace_translation_toggle.toolTip()


def test_active_profile_reconnects_after_target_title_changes(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    original = _game_window(title="YouTube - Original video")
    changed = replace(original, title="YouTube - Different video")
    profile = ManageGameProfiles(object()).new_from_window(
        original,
        profile_name="YouTube 번역",
    )
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    presenter = MainPresenter(
        window,
        TrackGameWindow(FakeWindowCatalog((changed,))),
        CaptureGameRegion(FakeCaptureProvider()),
        active_profile=profile,
        saved_profiles=(profile,),
        poll_interval_ms=10_000,
    )

    presenter.bind()

    qtbot.waitUntil(lambda: presenter._tracker.current == changed)
    assert presenter._active_profile == profile
    assert "자동 재연결됨" in window.status_label.text()
    presenter.close()


def test_profile_revision_or_window_identity_clears_confirmed_translation(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    original_window = _game_window()
    profile = ManageGameProfiles(object()).new_from_window(original_window)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.set_active_profile(profile)
    window.show_connected_game(original_window)

    def confirm() -> None:
        window.show_translation_result(
            source_text="The gate is open.",
            translation="문이 열려 있다.",
            confidence_text="",
            timing_text="전체 420ms",
        )

    confirm()
    window.set_active_profile(
        replace(profile, updated_at=profile.updated_at + timedelta(seconds=1))
    )
    assert window.translation_preview_label.text() == "아직 번역 결과가 없습니다."

    confirm()
    window.show_connected_game(replace(original_window, window_id=202))
    assert window.translation_preview_label.text() == "아직 번역 결과가 없습니다."


def test_saved_profile_list_shows_all_profiles_and_saved_capture(qtbot, tmp_path) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    manager = ManageGameProfiles(object())  # new_from_window is repository-free
    first = manager.new_from_window(
        _game_window(),
        profile_name="melonDS 설정",
    )
    second = manager.new_from_window(
        _game_window(
            window_id=202,
            process_id=88,
            title=(
                "Another Game — An Extremely Long Browser or Video Page Title "
                "That Must Stay on One Line"
            ),
        ),
        profile_name="다른 창 설정",
    )

    preview_path = tmp_path / "second.png"
    preview = QImage(16, 9, QImage.Format.Format_RGB32)
    preview.fill(QColor("#2563eb"))
    assert preview.save(str(preview_path), "PNG")

    window.set_saved_profiles(
        (first, second),
        active_profile_id=first.id,
        preview_paths={second.id: str(preview_path)},
    )

    summary = window.saved_profiles_label.text()
    assert "저장된 창 설정 2개" in summary
    assert window.saved_profiles_list.count() == 2
    assert "\n" not in window.saved_profiles_list.item(0).text()
    assert not window.saved_profiles_list.wordWrap()
    assert window.saved_profiles_list.textElideMode() is Qt.TextElideMode.ElideRight
    assert "melonDS 설정 · 사용 중" in window.saved_profiles_list.item(0).text()
    assert "다른 창 설정" in window.saved_profiles_list.item(1).text()
    assert second.matcher.title_pattern in window.saved_profiles_list.item(1).text()
    assert "예시 화면 없음" in window.saved_profiles_list.item(0).text()
    assert "예시 화면 보관됨" in window.saved_profiles_list.item(1).text()

    window.saved_profiles_list.setCurrentRow(1)

    assert not window.profile_preview_label.pixmap().isNull()
    assert "다른 창 설정" in window.profile_preview_details_label.text()


def test_saved_profile_preview_rejects_corrupt_or_oversized_image(
    qtbot,
    tmp_path,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    profile = ManageGameProfiles(object()).new_from_window(
        _game_window(),
        profile_name="손상 예시 화면",
    )
    preview_path = tmp_path / "preview.png"
    preview_path.write_bytes(b"not-a-png")

    window.set_saved_profiles(
        (profile,),
        active_profile_id=profile.id,
        preview_paths={profile.id: str(preview_path)},
    )

    assert window.profile_preview_label.pixmap().isNull()
    assert "예시 화면 없음" in window.saved_profiles_list.item(0).text()

    oversized = QImage(1281, 1, QImage.Format.Format_RGB32)
    oversized.fill(QColor("#2563eb"))
    assert oversized.save(str(preview_path), "PNG")
    window.set_saved_profiles(
        (profile,),
        active_profile_id=profile.id,
        preview_paths={profile.id: str(preview_path)},
    )

    assert window.profile_preview_label.pixmap().isNull()
    assert "예시 화면 없음" in window.saved_profiles_list.item(0).text()


def test_saved_profile_list_delete_requires_confirmation(qtbot, monkeypatch) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    profile = ManageGameProfiles(object()).new_from_window(
        _game_window(),
        profile_name="삭제할 설정",
    )
    emitted: list[str] = []
    window.bind_delete_saved_profile(emitted.append)
    window.set_saved_profiles((profile,), active_profile_id=profile.id)
    answers = iter(
        (
            QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *_args, **_kwargs: next(answers),
    )

    qtbot.mouseClick(
        window.delete_saved_profile_button,
        Qt.MouseButton.LeftButton,
    )
    assert emitted == []
    qtbot.mouseClick(
        window.delete_saved_profile_button,
        Qt.MouseButton.LeftButton,
    )
    assert emitted == [profile.id]


def test_profile_save_waits_for_inflight_window_refresh(qtbot, tmp_path) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    refresh_started = threading.Event()
    release_refresh = threading.Event()

    class BlockingRefreshCatalog(FakeWindowCatalog):
        block_refresh = False

        def list_visible(self) -> tuple[GameWindow, ...]:
            if self.block_refresh:
                refresh_started.set()
                release_refresh.wait(timeout=2)
            return super().list_visible()

    class MemoryProfileRepository:
        def __init__(self) -> None:
            self.profiles: dict[str, GameProfile] = {}
            self.active_id: str | None = None

        def list(self) -> tuple[GameProfile, ...]:
            return tuple(self.profiles.values())

        def get(self, profile_id: str) -> GameProfile | None:
            return self.profiles.get(profile_id)

        def save(self, profile: GameProfile, *, make_active: bool = False) -> None:
            self.profiles[profile.id] = profile
            if make_active:
                self.active_id = profile.id

        def delete(self, profile_id: str) -> bool:
            return self.profiles.pop(profile_id, None) is not None

        def get_active_profile_id(self) -> str | None:
            return self.active_id

        def set_active_profile_id(self, profile_id: str | None) -> None:
            self.active_id = profile_id

    catalog = BlockingRefreshCatalog((candidate,))
    repository = MemoryProfileRepository()
    manager = ManageGameProfiles(repository)
    preview_path = tmp_path / "saved-preview.png"
    preview = QImage(8, 6, QImage.Format.Format_RGB32)
    preview.fill(QColor("#16a34a"))
    assert preview.save(str(preview_path), "PNG")
    preview_thread_ids: list[int] = []
    preview_delete_thread_ids: list[int] = []

    def save_profile_preview(
        _profile_id: str,
        _profile_updated_at: datetime,
        _frame: CapturedFrame,
    ) -> str:
        preview_thread_ids.append(threading.get_ident())
        return str(preview_path)

    def delete_profile_preview(_profile_id: str) -> bool:
        preview_delete_thread_ids.append(threading.get_ident())
        return True

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        profile_manager=manager,
        save_profile_preview=save_profile_preview,
        delete_profile_preview=delete_profile_preview,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    draft = manager.new_from_window(candidate, profile_name="대기 후 저장")
    presenter._profile_editor_frame = FakeCaptureProvider().capture_client(candidate)
    ui_thread_id = threading.get_ident()

    catalog.block_refresh = True
    presenter.refresh_connection()
    assert refresh_started.wait(timeout=1)
    presenter.save_game_profile(draft)

    assert not repository.profiles
    assert "확인한 뒤" in window.profile_status_label.text()
    release_refresh.set()
    qtbot.waitUntil(lambda: len(repository.profiles) == 1)
    qtbot.waitUntil(lambda: window.saved_profiles_list.count() == 1)
    assert "대기 후 저장" in window.saved_profiles_list.item(0).text()

    assert repository.active_id == draft.id
    assert preview_thread_ids and preview_thread_ids[0] != ui_thread_id
    assert "예시 화면 보관됨" in window.saved_profiles_list.item(0).text()
    assert presenter._pending_profile_save is None

    presenter.delete_game_profile(draft.id)
    qtbot.waitUntil(lambda: not repository.profiles)
    qtbot.waitUntil(lambda: window.saved_profiles_list.count() == 0)
    assert preview_delete_thread_ids[0] != ui_thread_id
    presenter.close()


def test_translation_surfaces_override_a_white_inherited_text_color(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    inherited_palette = window.palette()
    inherited_palette.setColor(QPalette.ColorRole.Window, QColor("#111827"))
    inherited_palette.setColor(QPalette.ColorRole.WindowText, QColor("#ffffff"))
    window.setPalette(inherited_palette)
    window.show()

    assert window.source_preview_label.textFormat() is Qt.TextFormat.PlainText
    assert window.translation_preview_label.textFormat() is Qt.TextFormat.PlainText
    assert (
        window.source_preview_label.palette().color(QPalette.ColorRole.Window).name()
        == "#f8fafc"
    )
    assert (
        window.source_preview_label.palette()
        .color(QPalette.ColorRole.WindowText)
        .name()
        == "#0f172a"
    )
    assert (
        window.translation_preview_label.palette()
        .color(QPalette.ColorRole.Window)
        .name()
        == "#ffffff"
    )
    assert (
        window.translation_preview_label.palette()
        .color(QPalette.ColorRole.WindowText)
        .name()
        == "#0f172a"
    )


def test_unavailable_capture_stays_disabled_after_window_connection(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    unavailable_capture = Availability(
        CapabilityState.UNAVAILABLE,
        "화면 캡처를 사용할 수 없음",
    )
    capabilities = CapabilityReport(
        available,
        unavailable_capture,
        available,
        available,
    )
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)

    window.show_connected_game(_game_window())

    assert not window.capture_test_button.isEnabled()
    assert "사용할 수 없음" in window.capture_test_button.toolTip()


def test_presenter_refreshes_window_status_once_per_click(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    catalog = FakeWindowCatalog()
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    window.find_game_button.click()
    qtbot.waitUntil(lambda: catalog.calls == 1 and window.find_game_button.isEnabled())
    assert catalog.thread_ids != [threading.get_ident()]
    assert "찾지 못했습니다" in window.status_label.text()
    presenter.close()


def test_presenter_selects_and_tracks_a_game_window_off_the_ui_thread(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()

    window.find_game_button.click()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    assert catalog.thread_ids[0] != threading.get_ident()
    assert window.connect_game_button.isVisible()

    window.connect_game_button.click()
    assert "연결됨" in window.status_label.text()
    assert "DPI 144" in window.status_label.text()
    assert window.capture_test_button.isEnabled()

    replacement = _game_window(window_id=202, process_id=88, client_width=1600)
    catalog.windows = (replacement,)
    presenter.refresh_connection()
    qtbot.waitUntil(lambda: "자동 재연결됨" in window.status_label.text())
    assert "1600x720" in window.status_label.text()
    presenter.close()


def test_capture_preview_runs_off_ui_thread_and_owns_the_bgra_image(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    capture_provider = FakeCaptureProvider()
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(capture_provider),
        poll_interval_ms=10_000,
    )
    presenter.bind()

    window.find_game_button.click()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    window.connect_game_button.click()
    window.capture_test_button.click()

    qtbot.waitUntil(lambda: "캡처 완료" in window.capture_status_label.text())
    assert capture_provider.calls == 1
    assert len(capture_provider.thread_ids) == 1
    assert capture_provider.thread_ids[0] != threading.get_ident()
    assert "4x3" in window.capture_status_label.text()
    assert "4.2ms" in window.capture_status_label.text()
    pixmap = window.capture_preview_label.pixmap()
    assert pixmap is not None
    assert not pixmap.isNull()
    assert window.capture_test_button.isEnabled()
    presenter.close()


def test_repeated_large_capture_previews_do_not_grow_the_window(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.resize(800, 720)
    window.show()
    qtbot.waitExposed(window)
    initial_size = window.size()
    frame = CapturedFrame(
        width=2560,
        height=1400,
        stride=2560 * 4,
        data=b"\x20\x50\x80\xff" * (2560 * 1400),
        capture_ms=1.0,
    )

    for _ in range(6):
        window.show_capture_preview(
            frame,
            capture_ms=1.0,
            crop_ms=0.0,
            black_frame=False,
        )
        qtbot.wait(1)

    assert window.size() == initial_size
    assert (
        window.capture_preview_label.sizePolicy().horizontalPolicy()
        is QSizePolicy.Policy.Ignored
    )


def test_profile_save_remains_active_when_follow_up_window_refresh_fails(
    qtbot,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()

    class SaveRefreshCatalog(FakeWindowCatalog):
        fail_refresh = False

        def list_visible(self) -> tuple[GameWindow, ...]:
            if self.fail_refresh:
                raise OSError("window refresh failed after durable save")
            return super().list_visible()

    catalog = SaveRefreshCatalog((candidate,))

    class MemoryProfileRepository:
        def __init__(self) -> None:
            self.profiles: dict[str, GameProfile] = {}
            self.active_id: str | None = None
            self.thread_ids: list[int] = []

        def list(self) -> tuple[GameProfile, ...]:
            self.thread_ids.append(threading.get_ident())
            return tuple(self.profiles.values())

        def get(self, profile_id: str) -> GameProfile | None:
            self.thread_ids.append(threading.get_ident())
            return self.profiles.get(profile_id)

        def save(
            self,
            profile: GameProfile,
            *,
            make_active: bool = False,
        ) -> None:
            self.thread_ids.append(threading.get_ident())
            self.profiles[profile.id] = profile
            if make_active:
                self.active_id = profile.id

        def delete(self, profile_id: str) -> bool:
            self.thread_ids.append(threading.get_ident())
            deleted = self.profiles.pop(profile_id, None) is not None
            if deleted and self.active_id == profile_id:
                self.active_id = None
            return deleted

        def get_active_profile_id(self) -> str | None:
            self.thread_ids.append(threading.get_ident())
            return self.active_id

        def set_active_profile_id(self, profile_id: str | None) -> None:
            self.thread_ids.append(threading.get_ident())
            self.active_id = profile_id

    repository = MemoryProfileRepository()
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        profile_manager=ManageGameProfiles(repository),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()

    window.profile_editor_button.click()
    qtbot.waitUntil(window.profile_editor_dialog.isVisible)
    dialog = window.profile_editor_dialog
    dialog.profile_name_edit.setText("My Game Profile")
    catalog.fail_refresh = True
    dialog.save_button.click()
    qtbot.waitUntil(lambda: "저장했습니다" in dialog.status_label.text())

    assert len(repository.profiles) == 1
    saved = next(iter(repository.profiles.values()))
    assert repository.active_id == saved.id
    assert saved.default_region.rect == dialog.selected_region.rect
    assert "My Game Profile" in window.profile_status_label.text()
    assert "잠시 후" in window.profile_status_label.text()
    assert window.translate_test_button.text() == "기본 영역 번역 테스트"
    assert repository.thread_ids
    assert all(thread_id != threading.get_ident() for thread_id in repository.thread_ids)
    presenter.close()


def test_black_capture_is_explicitly_reported(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    capture_provider = FakeCaptureProvider(black=True)
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(capture_provider),
        poll_interval_ms=10_000,
    )
    presenter.bind()

    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    presenter.capture_connected_game()

    qtbot.waitUntil(lambda: "검은 프레임 감지" in window.capture_status_label.text())
    presenter.close()


def test_minimize_disconnect_and_restore_update_capture_availability(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()

    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    assert window.capture_test_button.isEnabled()

    catalog.windows = (_game_window(minimized=True),)
    presenter.refresh_connection()
    qtbot.waitUntil(lambda: "최소화됨" in window.status_label.text())
    assert not window.capture_test_button.isEnabled()
    presenter.capture_connected_game()
    assert "최소화" in window.capture_status_label.text()

    catalog.windows = (_game_window(minimized=False),)
    presenter.refresh_connection()
    qtbot.waitUntil(lambda: window.capture_test_button.isEnabled())

    catalog.windows = ()
    presenter.refresh_connection()
    qtbot.waitUntil(lambda: "연결이 끊겼습니다" in window.status_label.text())
    assert not window.capture_test_button.isEnabled()
    presenter.capture_connected_game()
    assert "연결된 번역 대상 창이 없습니다" in window.capture_status_label.text()
    presenter.close()


def test_capture_failure_is_reported_and_actions_are_reenabled(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))

    class FailingCaptureProvider:
        def capture_client(self, window: GameWindow) -> CapturedFrame:
            raise OSError("BitBlt failed")

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FailingCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()

    presenter.capture_connected_game()

    qtbot.waitUntil(lambda: "BitBlt failed" in window.capture_status_label.text())
    assert window.capture_test_button.isEnabled()
    assert window.find_game_button.isEnabled()
    presenter.close()


def test_window_scan_and_capture_share_one_background_work_slot(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    capture_started = threading.Event()
    release_capture = threading.Event()

    class BlockingCaptureProvider(FakeCaptureProvider):
        def capture_client(self, game_window: GameWindow) -> CapturedFrame:
            capture_started.set()
            release_capture.wait(timeout=2)
            return super().capture_client(game_window)

    capture_provider = BlockingCaptureProvider()
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(capture_provider),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()

    presenter.capture_connected_game()
    assert capture_started.wait(timeout=1)
    assert not window.capture_test_button.isEnabled()
    assert not window.find_game_button.isEnabled()
    presenter.refresh_connection()
    assert catalog.calls == 1

    release_capture.set()
    qtbot.waitUntil(lambda: "캡처 완료" in window.capture_status_label.text())
    assert capture_provider.calls == 1
    assert window.capture_test_button.isEnabled()
    assert window.find_game_button.isEnabled()
    presenter.close()


def test_capture_result_is_discarded_when_target_disconnects_before_completion(
    qtbot,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    capture_started = threading.Event()
    release_capture = threading.Event()

    class BlockingCaptureProvider(FakeCaptureProvider):
        def capture_client(self, game_window: GameWindow) -> CapturedFrame:
            capture_started.set()
            release_capture.wait(timeout=2)
            return super().capture_client(game_window)

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(BlockingCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()

    presenter.capture_connected_game()
    assert capture_started.wait(timeout=1)
    catalog.windows = ()
    presenter.refresh_connection()
    release_capture.set()

    qtbot.waitUntil(lambda: "이전 캡처 결과" in window.capture_status_label.text())
    assert "연결이 끊겼습니다" in window.status_label.text()
    preview = window.capture_preview_label.pixmap()
    assert preview is None or preview.isNull()
    assert not window.capture_test_button.isEnabled()
    presenter.close()


def test_live_minimize_failure_refreshes_state_before_reenabling_capture(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))

    class MinimizedCaptureProvider:
        def capture_client(self, game_window: GameWindow) -> CapturedFrame:
            del game_window
            raise WindowMinimizedError

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(MinimizedCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    assert window.capture_test_button.isEnabled()

    catalog.windows = (_game_window(minimized=True),)
    presenter.capture_connected_game()

    qtbot.waitUntil(lambda: "최소화됨" in window.status_label.text())
    assert "최소화되어 캡처할 수 없습니다" in window.capture_status_label.text()
    assert not window.capture_test_button.isEnabled()
    presenter.close()


def test_presenter_close_is_bounded_and_suppresses_late_capture_result(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    capture_started = threading.Event()
    release_capture = threading.Event()

    class StuckCaptureProvider(FakeCaptureProvider):
        def capture_client(self, game_window: GameWindow) -> CapturedFrame:
            capture_started.set()
            release_capture.wait()
            return super().capture_client(game_window)

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(StuckCaptureProvider()),
        poll_interval_ms=10_000,
        shutdown_wait_seconds=0.05,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    presenter.capture_connected_game()
    assert capture_started.wait(timeout=1)
    active_task = presenter._active_task
    started_at = monotonic()

    presenter.close()

    assert monotonic() - started_at < 0.5
    assert active_task is not None
    assert active_task.is_alive
    release_capture.set()
    assert active_task.wait(timeout=1)
    qtbot.wait(20)
    assert "캡처 완료" not in window.capture_status_label.text()


def test_presenter_keeps_candidates_visible_when_identity_cannot_build_a_matcher(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    candidate = _game_window(process_name="")
    catalog = FakeWindowCatalog((candidate,))
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()

    window.find_game_button.click()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    window.connect_game_button.click()

    assert "Process, Class, Title" in window.status_label.text()
    assert window.window_selector.count() == 1
    assert window.connect_game_button.isVisible()
    presenter.close()


def test_presenter_close_waits_for_an_active_native_scan(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    scan_started = threading.Event()
    release_scan = threading.Event()

    class BlockingCatalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            scan_started.set()
            release_scan.wait(timeout=2)
            return ()

    presenter = MainPresenter(
        window,
        TrackGameWindow(BlockingCatalog()),
        CaptureGameRegion(FakeCaptureProvider()),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    window.find_game_button.click()
    assert scan_started.wait(timeout=1)
    release_timer = threading.Timer(0.05, release_scan.set)
    release_timer.start()
    started_at = monotonic()
    active_task = presenter._active_task

    presenter.close()

    release_timer.join(timeout=1)
    assert monotonic() - started_at >= 0.04
    assert active_task is not None
    assert not active_task.is_alive


def test_presenter_close_is_bounded_when_a_native_scan_does_not_return(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    release_scan = threading.Event()

    class StuckCatalog:
        def list_visible(self) -> tuple[GameWindow, ...]:
            release_scan.wait()
            return ()

    presenter = MainPresenter(
        window,
        TrackGameWindow(StuckCatalog()),
        CaptureGameRegion(FakeCaptureProvider()),
        poll_interval_ms=10_000,
        shutdown_wait_seconds=0.05,
    )
    presenter.bind()
    window.find_game_button.click()
    qtbot.waitUntil(
        lambda: presenter._active_task is not None and presenter._active_task.is_alive
    )
    active_task = presenter._active_task
    started_at = monotonic()

    presenter.close()

    assert monotonic() - started_at < 0.5
    assert active_task is not None
    assert active_task.is_alive
    release_scan.set()
    assert active_task.wait(timeout=1)


def test_ai_settings_are_saved_and_connection_probe_runs_off_ui_thread(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    initial_settings = _external_ai_settings()
    window = MainWindow(
        capabilities,
        minimize_to_tray=False,
        ai_settings=initial_settings,
    )
    qtbot.addWidget(window)
    saved: list[AiSettings] = []
    probe_thread_ids: list[int] = []

    def probe(
        settings: AiSettings,
        is_cancelled,
    ) -> AiConnectionProbeResult:
        assert settings.model == "updated-wsl-model"
        assert not is_cancelled()
        probe_thread_ids.append(threading.get_ident())
        return _successful_ai_probe()

    presenter = MainPresenter(
        window,
        TrackGameWindow(FakeWindowCatalog()),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=initial_settings,
        save_ai_settings=saved.append,
        probe_ai_connection=probe,
        poll_interval_ms=10_000,
    )
    presenter.bind()

    window.settings_button.click()
    dialog = window.ai_settings_dialog
    qtbot.waitUntil(dialog.isVisible)
    dialog.model_edit.setText("updated-wsl-model")
    dialog.timeout_spin.setValue(12.5)
    dialog.save_button.click()

    assert saved[-1].model == "updated-wsl-model"
    assert saved[-1].timeout_seconds == 12.5
    assert "저장했습니다" in dialog.status_label.text()

    dialog.test_button.click()
    qtbot.waitUntil(lambda: "연결 성공" in dialog.status_label.text())

    assert len(probe_thread_ids) == 1
    assert probe_thread_ids[0] != threading.get_ident()
    assert "첫 응답 125ms" in dialog.status_label.text()
    assert "전체 응답 480ms" in dialog.status_label.text()
    assert "번역 내용 검사 2.5ms" in dialog.status_label.text()
    assert len(saved) == 2
    assert window.settings_button.isEnabled()
    presenter.close()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (AiConnectionProbeStatus.TRANSPORT_ERROR, "연결하지 못했습니다"),
        (AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR, "한국어 번역 응답을"),
        (AiConnectionProbeStatus.CORRELATION_ERROR, "한국어 번역 응답을"),
    ],
)
def test_ai_probe_errors_are_presented_without_technical_details(
    qtbot,
    status: AiConnectionProbeStatus,
    expected: str,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    settings = _external_ai_settings()
    window = MainWindow(
        capabilities,
        minimize_to_tray=False,
        ai_settings=settings,
    )
    qtbot.addWidget(window)

    def probe(_settings, _is_cancelled) -> AiConnectionProbeResult:
        transport_succeeded = (
            status is AiConnectionProbeStatus.PLAIN_VALIDATION_ERROR
        )
        return AiConnectionProbeResult(
            status=status,
            transport_succeeded=transport_succeeded,
            first_delta_ms=10.0 if transport_succeeded else None,
            stream_ms=20.0,
            validation_ms=1.0,
            total_ms=21.0,
            plain_validation_succeeded=False,
            delta_count=1 if transport_succeeded else 0,
        )

    presenter = MainPresenter(
        window,
        TrackGameWindow(FakeWindowCatalog()),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=settings,
        probe_ai_connection=probe,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.open_ai_settings()

    window.ai_settings_dialog.test_button.click()
    qtbot.waitUntil(lambda: expected in window.ai_settings_dialog.status_label.text())

    message = window.ai_settings_dialog.status_label.text()
    assert "Traceback" not in message
    assert "httpx" not in message
    presenter.close()


def test_ai_probe_can_be_cancelled_and_releases_the_shared_work_slot(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    settings = _external_ai_settings()
    window = MainWindow(
        capabilities,
        minimize_to_tray=False,
        ai_settings=settings,
    )
    qtbot.addWidget(window)
    started = threading.Event()
    observed_cancel = threading.Event()

    def probe(_settings, is_cancelled) -> AiConnectionProbeResult:
        started.set()
        while not is_cancelled():
            observed_cancel.wait(timeout=0.01)
        observed_cancel.set()
        return AiConnectionProbeResult(
            status=AiConnectionProbeStatus.CANCELLED,
            transport_succeeded=False,
            first_delta_ms=None,
            stream_ms=1.0,
            validation_ms=0.0,
            total_ms=1.0,
            plain_validation_succeeded=False,
            delta_count=0,
        )

    catalog = FakeWindowCatalog()
    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=settings,
        probe_ai_connection=probe,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.open_ai_settings()
    window.ai_settings_dialog.test_button.click()
    assert started.wait(timeout=1)

    assert not window.find_game_button.isEnabled()
    assert not window.settings_button.isEnabled()
    presenter.refresh_game_windows()
    assert catalog.calls == 0

    window.ai_settings_dialog.cancel_test_button.click()
    qtbot.waitUntil(
        lambda: "취소했습니다" in window.ai_settings_dialog.status_label.text()
    )

    assert observed_cancel.is_set()
    assert presenter._active_task is None
    assert window.find_game_button.isEnabled()
    assert window.settings_button.isEnabled()
    presenter.close()


def test_presenter_close_cancels_ai_probe_and_suppresses_late_success(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    settings = _external_ai_settings()
    window = MainWindow(
        capabilities,
        minimize_to_tray=False,
        ai_settings=settings,
    )
    qtbot.addWidget(window)
    started = threading.Event()
    cancellation_seen = threading.Event()
    release = threading.Event()

    def probe(_settings, is_cancelled) -> AiConnectionProbeResult:
        started.set()
        while not is_cancelled():
            cancellation_seen.wait(timeout=0.01)
        cancellation_seen.set()
        release.wait(timeout=2)
        return _successful_ai_probe()

    presenter = MainPresenter(
        window,
        TrackGameWindow(FakeWindowCatalog()),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=settings,
        probe_ai_connection=probe,
        poll_interval_ms=10_000,
        shutdown_wait_seconds=0.05,
    )
    presenter.bind()
    presenter.open_ai_settings()
    window.ai_settings_dialog.test_button.click()
    assert started.wait(timeout=1)
    active_task = presenter._active_task
    status_before_close = window.ai_settings_dialog.status_label.text()

    presenter.close()

    assert cancellation_seen.is_set()
    assert active_task is not None and active_task.is_alive
    release.set()
    assert active_task.wait(timeout=1)
    qtbot.wait(20)
    assert window.ai_settings_dialog.status_label.text() == status_before_close
    assert "연결 성공" not in window.ai_settings_dialog.status_label.text()


def test_phase6_translation_streams_preview_and_commits_off_ui_thread(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show()
    assert window.source_preview_label.textFormat() is Qt.TextFormat.PlainText
    assert window.translation_preview_label.textFormat() is Qt.TextFormat.PlainText
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    preview_sent = threading.Event()
    release = threading.Event()
    worker_threads: list[int] = []
    correlation = _translation_correlation()

    def run_translation(game_window, is_cancelled, is_current, preview_sink):
        worker_threads.append(threading.get_ident())
        assert game_window == candidate
        assert not is_cancelled()
        assert is_current()
        preview_sink.update(
            DefaultRegionTranslationPreview(
                correlation=correlation,
                source_text="The lantern flickers.",
                translation="등불이",
                first_delta_ms=90,
            )
        )
        preview_sent.set()
        release.wait(timeout=1)
        return _translation_result(
            DefaultRegionTranslationStatus.SUCCEEDED,
            correlation=correlation,
        )

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=_external_ai_settings(),
        run_default_translation=run_translation,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    assert window.translate_test_button.isEnabled()

    window.translate_test_button.click()
    qtbot.waitUntil(preview_sent.is_set)
    qtbot.waitUntil(lambda: "임시 번역" in window.translation_status_label.text())
    assert window.translation_preview_label.text() == "[임시 번역]\n등불이"
    assert window.cancel_translation_button.isEnabled()

    release.set()
    qtbot.waitUntil(lambda: "번역 완료" in window.translation_status_label.text())
    assert worker_threads[0] != threading.get_ident()
    assert window.source_preview_label.text() == "The lantern flickers."
    assert window.translation_preview_label.text() == "등불이 깜빡인다."
    assert "전체 445ms" in window.translation_timing_label.text()
    assert "첫 미리보기 92ms" in window.translation_timing_label.text()
    assert window.translate_test_button.isEnabled()
    assert not window.cancel_translation_button.isEnabled()
    presenter.close()


def test_phase6_translation_cancel_clears_provisional_text(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    preview_sent = threading.Event()
    cancel_poll = threading.Event()
    abort_saw_task_cancelled = threading.Event()
    cancellation_checks = []
    correlation = _translation_correlation()

    def run_translation(_window, is_cancelled, _is_current, preview_sink):
        cancellation_checks.append(is_cancelled)
        preview_sink.update(
            DefaultRegionTranslationPreview(
                correlation=correlation,
                source_text="The lantern flickers.",
                translation="폐기할 임시 번역",
                first_delta_ms=10,
            )
        )
        preview_sent.set()
        while not is_cancelled():
            cancel_poll.wait(timeout=0.01)
        preview_sink.clear(correlation)
        return _translation_result(
            DefaultRegionTranslationStatus.CANCELLED,
            correlation=correlation,
        )

    def cancel_profile_translation() -> None:
        if cancellation_checks and cancellation_checks[0]():
            abort_saw_task_cancelled.set()

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=_external_ai_settings(),
        run_default_translation=run_translation,
        cancel_profile_translation=cancel_profile_translation,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    window.translate_test_button.click()
    qtbot.waitUntil(preview_sent.is_set)
    qtbot.waitUntil(
        lambda: window.translation_preview_label.text()
        == "[임시 번역]\n폐기할 임시 번역"
    )
    window.cancel_translation_button.click()

    qtbot.waitUntil(lambda: "취소했습니다" in window.translation_status_label.text())
    assert abort_saw_task_cancelled.is_set()
    assert "폐기할 임시 번역" not in window.translation_preview_label.text()
    assert window.translate_test_button.isEnabled()
    presenter.close()


def test_confirmed_translation_is_restored_when_next_attempt_fails(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show_translation_result(
        source_text="The gate is open.",
        translation="문이 열려 있다.",
        confidence_text="OCR 신뢰도 97%",
        timing_text="전체 420ms",
    )

    window.set_translation_busy(True, scope_name="대사")
    assert window.translation_preview_label.text() == "문이 열려 있다."
    assert "이전 확정 번역을 유지" in window.translation_status_label.text()

    window.show_translation_stream_preview(
        source_text="Wait here.",
        partial_translation="여기서",
        first_delta_ms=84,
    )
    assert window.translation_preview_label.text() == "[임시 번역]\n여기서"

    window.clear_translation_stream_preview()
    window.show_translation_error("AI 서버에서 번역을 완료하지 못했습니다.")

    assert window.source_preview_label.text() == "The gate is open."
    assert window.translation_preview_label.text() == "문이 열려 있다."
    assert window.translation_timing_label.text() == "전체 420ms"
    assert "이전 확정 번역을 유지" in window.translation_status_label.text()


def test_disconnect_clears_confirmed_translation_before_error(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    window.show_translation_result(
        source_text="The gate is open.",
        translation="문이 열려 있다.",
        confidence_text="",
        timing_text="전체 420ms",
    )

    window.show_game_disconnected()
    window.show_translation_error("번역 대상 창 연결이 끊겼습니다.")

    assert window.translation_preview_label.text() == "표시할 번역 결과가 없습니다."
    assert "이전 확정 번역을 유지" not in window.translation_status_label.text()


def test_phase6_translation_discards_result_after_live_window_disconnect(qtbot) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    preview_sent = threading.Event()
    release = threading.Event()
    correlation = _translation_correlation()

    def run_translation(_window, _is_cancelled, _is_current, preview_sink):
        preview_sink.update(
            DefaultRegionTranslationPreview(
                correlation=correlation,
                source_text="The lantern flickers.",
                translation="표시하면 안 되는 번역",
                first_delta_ms=10,
            )
        )
        preview_sent.set()
        release.wait(timeout=1)
        return _translation_result(
            DefaultRegionTranslationStatus.SUCCEEDED,
            correlation=correlation,
        )

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=_external_ai_settings(),
        run_default_translation=run_translation,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    window.translate_test_button.click()
    qtbot.waitUntil(preview_sent.is_set)

    catalog.windows = ()
    release.set()

    qtbot.waitUntil(lambda: "상태가 바뀌어" in window.translation_status_label.text())
    assert "표시하면 안 되는 번역" not in window.translation_preview_label.text()
    assert "등불이 깜빡인다." not in window.translation_preview_label.text()
    presenter.close()


@pytest.mark.parametrize(
    ("status", "expected_message"),
    [
        (DefaultRegionTranslationStatus.BLACK_FRAME, "검게 캡처"),
        (DefaultRegionTranslationStatus.WINDOW_MINIMIZED, "최소화"),
        (DefaultRegionTranslationStatus.OCR_EMPTY, "문장을 찾지 못했습니다"),
        (DefaultRegionTranslationStatus.OCR_LOW_CONFIDENCE, "신뢰도가 낮아"),
        (DefaultRegionTranslationStatus.PROVIDER_ERROR, "AI 서버"),
    ],
)
def test_phase6_translation_presents_safe_failure_states(
    qtbot,
    status: DefaultRegionTranslationStatus,
    expected_message: str,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))

    def run_translation(_window, _is_cancelled, _is_current, _preview_sink):
        return _translation_result(status)

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=_external_ai_settings(),
        run_default_translation=run_translation,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    window.translate_test_button.click()

    qtbot.waitUntil(
        lambda: expected_message in window.translation_status_label.text()
    )
    assert "표시할" in window.translation_preview_label.text()
    assert window.translate_test_button.isEnabled()
    presenter.close()


def test_phase6_broken_ocr_runtime_disables_repeated_translation_attempts(
    qtbot,
) -> None:
    available = Availability(CapabilityState.AVAILABLE)
    capabilities = CapabilityReport(available, available, available, available)
    window = MainWindow(capabilities, minimize_to_tray=False)
    qtbot.addWidget(window)
    candidate = _game_window()
    catalog = FakeWindowCatalog((candidate,))
    runner_calls = 0

    def run_translation(_window, _is_cancelled, _is_current, _preview_sink):
        nonlocal runner_calls
        runner_calls += 1
        raise CapabilityUnavailable("ocr", "broken Paddle import")

    presenter = MainPresenter(
        window,
        TrackGameWindow(catalog),
        CaptureGameRegion(FakeCaptureProvider()),
        ai_settings=_external_ai_settings(),
        run_default_translation=run_translation,
        poll_interval_ms=10_000,
    )
    presenter.bind()
    presenter.refresh_game_windows()
    qtbot.waitUntil(lambda: window.window_selector.count() == 1)
    presenter.connect_selected_game()
    window.translate_test_button.click()

    qtbot.waitUntil(lambda: "앱을 재시작" in window.translation_status_label.text())
    assert runner_calls == 1
    assert not window.translate_test_button.isEnabled()
    presenter.open_ai_settings()
    presenter._refresh_translation_availability()
    assert not window.translate_test_button.isEnabled()
    assert runner_calls == 1
    presenter.close()
