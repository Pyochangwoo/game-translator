from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from game_translator.application.ports.window_catalog import WindowCatalog
from game_translator.domain.models import GameWindow
from game_translator.domain.window_matcher import WindowMatcher


class WindowTrackingState(StrEnum):
    CONNECTED = "connected"
    RECONNECTED = "reconnected"
    SELECTION_REQUIRED = "selection_required"
    DISCONNECTED = "disconnected"


class WindowChange(StrEnum):
    MOVED = "moved"
    RESIZED = "resized"
    DPI_CHANGED = "dpi_changed"
    MINIMIZED = "minimized"
    RESTORED = "restored"
    EXITED = "exited"
    RECONNECTED = "reconnected"


@dataclass(frozen=True, slots=True)
class WindowTrackingResult:
    state: WindowTrackingState
    window: GameWindow | None = None
    candidates: tuple[GameWindow, ...] = ()
    changes: frozenset[WindowChange] = frozenset()


class TrackGameWindow:
    """Track one user-selected game window through an abstract window catalog."""

    def __init__(self, catalog: WindowCatalog) -> None:
        self._catalog = catalog
        self._matcher: WindowMatcher | None = None
        self._current: GameWindow | None = None

    @property
    def current(self) -> GameWindow | None:
        return self._current

    @property
    def matcher(self) -> WindowMatcher | None:
        return self._matcher

    def select(
        self,
        window: GameWindow,
        matcher: WindowMatcher | None = None,
    ) -> WindowTrackingResult:
        selected_matcher = WindowMatcher.from_window(window) if matcher is None else matcher
        if not isinstance(selected_matcher, WindowMatcher):
            raise TypeError("matcher must be WindowMatcher or None.")
        if not selected_matcher.matches_stable_identity(window):
            raise ValueError("선택한 창이 저장된 Profile matcher와 일치하지 않습니다.")
        # Explicit selection may accept a changed title, but a malformed saved
        # title pattern must still fail before it becomes the active matcher.
        selected_matcher.matches(window)
        self._matcher = selected_matcher
        self._current = window
        return WindowTrackingResult(WindowTrackingState.CONNECTED, window=window)

    def restore(self, matcher: WindowMatcher) -> WindowTrackingResult:
        if not isinstance(matcher, WindowMatcher):
            raise TypeError("matcher must be WindowMatcher.")
        self._matcher = matcher
        self._current = None
        return self.refresh()

    def discover(self) -> WindowTrackingResult:
        """Forget the current selection and list windows for an explicit user choice."""
        self._matcher = None
        self._current = None
        return self.refresh()

    def refresh(self) -> WindowTrackingResult:
        windows = tuple(self._catalog.list_visible())
        if self._matcher is None:
            if windows:
                return WindowTrackingResult(
                    WindowTrackingState.SELECTION_REQUIRED,
                    candidates=windows,
                )
            return WindowTrackingResult(WindowTrackingState.DISCONNECTED)

        previous = self._current
        if previous is not None:
            current = next(
                (
                    window
                    for window in windows
                    if window.window_id == previous.window_id
                    and window.process_id == previous.process_id
                    and self._matcher.matches_stable_identity(window)
                ),
                None,
            )
            if current is not None:
                changes = _window_changes(previous, current)
                self._current = current
                return WindowTrackingResult(
                    WindowTrackingState.CONNECTED,
                    window=current,
                    changes=changes,
                )

        exact_matches = tuple(
            window for window in windows if self._matcher.matches(window)
        )
        stable_matches = tuple(
            window
            for window in windows
            if self._matcher.matches_stable_identity(window)
        )
        matches = exact_matches if exact_matches else stable_matches
        if len(matches) == 1:
            current = matches[0]
            self._current = current
            return WindowTrackingResult(
                WindowTrackingState.RECONNECTED,
                window=current,
                changes=frozenset({WindowChange.RECONNECTED}),
            )

        was_connected = previous is not None
        self._current = None
        changes = frozenset({WindowChange.EXITED}) if was_connected else frozenset()
        if len(matches) > 1:
            return WindowTrackingResult(
                WindowTrackingState.SELECTION_REQUIRED,
                candidates=matches,
                changes=changes,
            )
        return WindowTrackingResult(
            WindowTrackingState.DISCONNECTED,
            changes=changes,
        )


def _window_changes(
    previous: GameWindow,
    current: GameWindow,
) -> frozenset[WindowChange]:
    changes: set[WindowChange] = set()
    if (previous.client_x, previous.client_y) != (current.client_x, current.client_y):
        changes.add(WindowChange.MOVED)
    if (previous.client_width, previous.client_height) != (
        current.client_width,
        current.client_height,
    ):
        changes.add(WindowChange.RESIZED)
    if previous.dpi != current.dpi:
        changes.add(WindowChange.DPI_CHANGED)
    if previous.minimized != current.minimized:
        changes.add(
            WindowChange.MINIMIZED if current.minimized else WindowChange.RESTORED
        )
    return frozenset(changes)
