import pytest

from game_translator.domain.models import GameWindow
from game_translator.domain.window_matcher import WindowMatcher


def _window(**overrides) -> GameWindow:
    values = {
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
    }
    values.update(overrides)
    return GameWindow(**values)


def test_window_matcher_uses_process_class_and_title_pattern() -> None:
    matcher = WindowMatcher("game.exe", "rgss player", r"pok.mon\s+insurgence")
    assert matcher.matches(_window())
    assert not matcher.matches(_window(process_name="other.exe"))
    assert not matcher.matches(_window(window_class="OtherClass"))
    assert not matcher.matches(_window(title="Pokémon Xenoverse"))


def test_stable_identity_ignores_title_but_still_requires_process_and_class() -> None:
    matcher = WindowMatcher("game.exe", "rgss player", r"Pokémon Insurgence")

    assert matcher.matches_stable_identity(_window(title="A different title"))
    assert not matcher.matches_stable_identity(_window(process_name="other.exe"))
    assert not matcher.matches_stable_identity(_window(window_class="OtherClass"))


def test_window_matcher_rejects_invalid_title_regex() -> None:
    with pytest.raises(ValueError, match="정규식"):
        WindowMatcher("", "", "[").matches(_window())


def test_matcher_from_selected_window_escapes_title_as_an_exact_pattern() -> None:
    selected = _window(title="Pokémon Insurgence [1.2]")
    matcher = WindowMatcher.from_window(selected)

    assert matcher.matches(_window(title="pokémon insurgence [1.2]"))
    assert not matcher.matches(_window(title="Pokémon Insurgence 1.2"))
    assert not matcher.matches(_window(title="Pokémon Insurgence [1.2] - Debug"))


def test_melonds_matcher_varies_only_fps_and_preserves_window_slot() -> None:
    selected = _window(
        process_name="melonDS.exe",
        window_class="Qt683QWindowIcon",
        title="[w1] [101/60] melonDS 1.1",
    )
    matcher = WindowMatcher.from_window(selected)

    assert matcher.matches(_window(
        process_name="melonDS.exe",
        window_class="Qt683QWindowIcon",
        title="[w1] [87/60] melonDS 1.1",
    ))
    assert not matcher.matches(_window(
        process_name="melonDS.exe",
        window_class="Qt683QWindowIcon",
        title="[w2] [87/60] melonDS 1.1",
    ))
    assert not matcher.matches(_window(
        process_name="melonDS.exe",
        window_class="Qt683QWindowIcon",
        title="[w1] [87/60] melonDS 1.2",
    ))


def test_non_melonds_bracketed_title_remains_exact() -> None:
    matcher = WindowMatcher.from_window(_window(title="[Status] My Game"))

    assert matcher.matches(_window(title="[Status] My Game"))
    assert not matcher.matches(_window(title="[Other] My Game"))


def test_matcher_requires_all_stable_selected_window_attributes() -> None:
    with pytest.raises(ValueError, match="Process, Class, Title"):
        WindowMatcher.from_window(_window(process_name=""))
