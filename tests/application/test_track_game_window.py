from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

import pytest

from game_translator.application.use_cases import (
    TrackGameWindow,
    WindowChange,
    WindowTrackingState,
)
from game_translator.domain.models import GameWindow
from game_translator.domain.window_matcher import WindowMatcher


class FakeWindowCatalog:
    def __init__(self, windows: Sequence[GameWindow] = ()) -> None:
        self.windows = tuple(windows)

    def list_visible(self) -> tuple[GameWindow, ...]:
        return self.windows


def _window(**overrides: object) -> GameWindow:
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
        "dpi": 96,
    }
    values.update(overrides)
    return GameWindow(**values)  # type: ignore[arg-type]


def test_tracker_requests_initial_selection_without_exposing_native_api() -> None:
    candidate = _window()
    tracker = TrackGameWindow(FakeWindowCatalog((candidate,)))

    result = tracker.refresh()

    assert result.state is WindowTrackingState.SELECTION_REQUIRED
    assert result.window is None
    assert result.candidates == (candidate,)


def test_tracker_updates_geometry_dpi_and_minimized_state() -> None:
    original = _window()
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    updated = replace(
        original,
        client_x=30,
        client_y=40,
        client_width=1600,
        client_height=900,
        dpi=144,
        minimized=True,
    )
    catalog.windows = (updated,)

    result = tracker.refresh()

    assert result.state is WindowTrackingState.CONNECTED
    assert result.window == updated
    assert result.changes == frozenset(
        {
            WindowChange.MOVED,
            WindowChange.RESIZED,
            WindowChange.DPI_CHANGED,
            WindowChange.MINIMIZED,
        }
    )

    restored = replace(updated, minimized=False)
    catalog.windows = (restored,)
    assert tracker.refresh().changes == frozenset({WindowChange.RESTORED})


def test_tracker_keeps_same_window_when_dynamic_status_title_changes() -> None:
    original = _window(
        process_name="melonDS.exe",
        window_class="MelonApplication.MainWindow",
        title="[w1] [60/60] melonDS 1.1",
    )
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    updated = replace(original, title="[w1] [92/60] melonDS 1.1")
    catalog.windows = (updated,)

    result = tracker.refresh()

    assert result.state is WindowTrackingState.CONNECTED
    assert result.window == updated


def test_tracker_reconnects_melonds_when_bracketed_status_prefix_changes() -> None:
    original = _window(
        process_name="melonDS.exe",
        window_class="MelonApplication.MainWindow",
        title="[w1] [60/60] melonDS 1.1",
    )
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    replacement = replace(
        original,
        window_id=202,
        process_id=88,
        title="[w1] [92/60] melonDS 1.1",
    )
    other_screen = replace(
        replacement,
        window_id=303,
        title="[w2] [92/60] melonDS 1.1",
    )
    catalog.windows = (replacement, other_screen)

    result = tracker.refresh()

    assert result.state is WindowTrackingState.RECONNECTED
    assert result.window == replacement


def test_tracker_auto_reconnects_a_single_match_after_selected_window_exits() -> None:
    original = _window()
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    replacement = replace(original, window_id=202, process_id=88)
    catalog.windows = (replacement,)

    result = tracker.refresh()

    assert result.state is WindowTrackingState.RECONNECTED
    assert result.window == replacement
    assert tracker.current == replacement
    assert result.changes == frozenset({WindowChange.RECONNECTED})


def test_tracker_requires_selection_when_reconnect_match_is_ambiguous() -> None:
    original = _window()
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    first = replace(original, window_id=202, process_id=88)
    second = replace(original, window_id=303, process_id=99)
    catalog.windows = (first, second)

    result = tracker.refresh()

    assert result.state is WindowTrackingState.SELECTION_REQUIRED
    assert result.window is None
    assert result.candidates == (first, second)
    assert result.changes == frozenset({WindowChange.EXITED})

    tracker.select(second)
    assert tracker.refresh().window == second


def test_tracker_becomes_disconnected_and_only_reports_exit_once() -> None:
    original = _window()
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    catalog.windows = ()

    first = tracker.refresh()
    second = tracker.refresh()

    assert first.state is WindowTrackingState.DISCONNECTED
    assert first.changes == frozenset({WindowChange.EXITED})
    assert second.state is WindowTrackingState.DISCONNECTED
    assert second.changes == frozenset()
    assert tracker.current is None


def test_tracker_rejects_a_reused_identity_that_no_longer_matches_the_game() -> None:
    original = _window()
    catalog = FakeWindowCatalog((original,))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)
    catalog.windows = (
        _window(
            process_name="Other.exe",
            window_class="Password Manager",
            title="Unrelated Window",
        ),
    )

    result = tracker.refresh()

    assert result.state is WindowTrackingState.DISCONNECTED
    assert result.window is None
    assert result.changes == frozenset({WindowChange.EXITED})


def test_explicit_discovery_forgets_the_current_matcher_and_lists_all_windows() -> None:
    original = _window()
    other = _window(
        window_id=202,
        process_id=88,
        process_name="Other.exe",
        window_class="Other Class",
        title="Pokémon Xenoverse",
    )
    catalog = FakeWindowCatalog((original, other))
    tracker = TrackGameWindow(catalog)
    tracker.select(original)

    result = tracker.discover()

    assert result.state is WindowTrackingState.SELECTION_REQUIRED
    assert result.candidates == (original, other)
    assert tracker.current is None
    assert tracker.matcher is None


def test_tracker_restores_a_persisted_matcher_and_reconnects() -> None:
    candidate = _window(title="Pokémon Insurgence v1.2")
    tracker = TrackGameWindow(FakeWindowCatalog((candidate,)))
    matcher = WindowMatcher("Game.exe", "RGSS Player", r"Insurgence v\d")

    result = tracker.restore(matcher)

    assert result.state is WindowTrackingState.RECONNECTED
    assert result.window == candidate
    assert tracker.matcher is matcher


def test_tracker_reconnects_to_a_unique_stable_identity_after_title_changes() -> None:
    original = _window(
        process_name="chrome.exe",
        window_class="Chrome_WidgetWin_1",
        title="YouTube - Original video",
    )
    replacement = replace(
        original,
        window_id=202,
        process_id=88,
        title="YouTube - Different video",
    )
    tracker = TrackGameWindow(FakeWindowCatalog((replacement,)))

    result = tracker.restore(WindowMatcher.from_window(original))

    assert result.state is WindowTrackingState.RECONNECTED
    assert result.window == replacement


def test_tracker_prefers_an_exact_title_over_other_stable_candidates() -> None:
    original = _window(
        process_name="chrome.exe",
        window_class="Chrome_WidgetWin_1",
        title="YouTube - Selected video",
    )
    changed_title = replace(
        original,
        window_id=202,
        process_id=88,
        title="YouTube - Different video",
    )
    exact_title = replace(original, window_id=303, process_id=99)
    tracker = TrackGameWindow(
        FakeWindowCatalog((changed_title, exact_title))
    )

    result = tracker.restore(WindowMatcher.from_window(original))

    assert result.state is WindowTrackingState.RECONNECTED
    assert result.window == exact_title


def test_tracker_requires_selection_for_multiple_stable_fallback_candidates() -> None:
    original = _window(
        process_name="chrome.exe",
        window_class="Chrome_WidgetWin_1",
        title="YouTube - Original video",
    )
    first = replace(
        original,
        window_id=202,
        process_id=88,
        title="YouTube - First changed video",
    )
    second = replace(
        original,
        window_id=303,
        process_id=99,
        title="YouTube - Second changed video",
    )
    unrelated = replace(
        original,
        window_id=404,
        process_id=111,
        process_name="notepad.exe",
        window_class="Notepad",
        title="Notes",
    )
    tracker = TrackGameWindow(
        FakeWindowCatalog((first, unrelated, second))
    )

    result = tracker.restore(WindowMatcher.from_window(original))

    assert result.state is WindowTrackingState.SELECTION_REQUIRED
    assert result.window is None
    assert result.candidates == (first, second)


def test_user_selection_accepts_changed_title_with_same_stable_identity() -> None:
    original = _window(
        process_name="chrome.exe",
        window_class="Chrome_WidgetWin_1",
        title="YouTube - Original video",
    )
    changed = replace(original, title="YouTube - Different video")
    tracker = TrackGameWindow(FakeWindowCatalog((changed,)))

    result = tracker.select(changed, WindowMatcher.from_window(original))

    assert result.state is WindowTrackingState.CONNECTED
    assert tracker.current == changed


def test_explicit_matcher_must_match_the_selected_window() -> None:
    candidate = _window()
    tracker = TrackGameWindow(FakeWindowCatalog((candidate,)))

    with pytest.raises(ValueError, match="matcher"):
        tracker.select(
            candidate,
            WindowMatcher("Other.exe", "Other", r"\AOther\Z"),
        )


def test_explicit_selection_rejects_a_malformed_saved_title_pattern() -> None:
    candidate = _window()
    tracker = TrackGameWindow(FakeWindowCatalog((candidate,)))

    with pytest.raises(ValueError, match="정규식"):
        tracker.select(
            candidate,
            WindowMatcher("Game.exe", "RGSS Player", "["),
        )
