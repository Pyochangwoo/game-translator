from game_translator.application.use_cases import (
    CaptureGameRegion,
    ManageGameProfiles,
    TrackGameWindow,
)
from game_translator.domain.models import (
    Availability,
    CapabilityReport,
    CapabilityState,
    CapturedFrame,
    GameWindow,
)
from game_translator.presentation.qt import main_presenter as presenter_module
from game_translator.presentation.qt.main_presenter import MainPresenter
from game_translator.presentation.qt.main_window import MainWindow


class _EmptyCatalog:
    def list_visible(self) -> tuple[GameWindow, ...]:
        return ()


class _UnusedCaptureProvider:
    def capture_client(self, _window: GameWindow) -> CapturedFrame:
        raise AssertionError("capture is not used by this presenter regression")


def _capabilities() -> CapabilityReport:
    available = Availability(CapabilityState.AVAILABLE)
    return CapabilityReport(available, available, available, available)


def _window(window_id: int) -> GameWindow:
    return GameWindow(
        window_id=window_id,
        process_id=902,
        process_name="Game.exe",
        window_class="GameWindow",
        title=f"Game {window_id}",
        client_x=100,
        client_y=200,
        client_width=1000,
        client_height=600,
        minimized=False,
    )


def test_deleting_another_saved_profile_keeps_the_open_editor(qtbot) -> None:
    manager = ManageGameProfiles(object())
    edited = manager.new_from_window(_window(901), profile_name="Editing Profile")
    deleted = manager.new_from_window(_window(903), profile_name="Deleted Profile")
    frame = CapturedFrame(
        width=2,
        height=1,
        stride=8,
        data=b"\x00\x00\x00\xff" * 2,
        capture_ms=1,
    )
    window = MainWindow(_capabilities(), minimize_to_tray=False)
    qtbot.addWidget(window)
    presenter = MainPresenter(
        window,
        TrackGameWindow(_EmptyCatalog()),
        CaptureGameRegion(_UnusedCaptureProvider()),
        saved_profiles=(edited, deleted),
        poll_interval_ms=10_000,
    )
    presenter.bind()
    window.show_profile_editor(edited, frame, persisted=True)
    presenter._profile_editor_frame = frame

    presenter._active_operation = "profile-delete"
    presenter._task_succeeded(presenter_module._ProfileDeleted(deleted.id))

    assert window.profile_editor_dialog.isVisible()
    assert window.profile_editor_dialog.profile == edited
    assert presenter._profile_editor_frame is frame
    assert presenter._saved_profiles == (edited,)
    presenter.close()
