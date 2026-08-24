from __future__ import annotations

import pytest

from game_translator.domain import (
    HotkeyAction,
    HotkeyBinding,
    HotkeyChord,
    HotkeyInvocation,
)


def test_hotkey_chord_is_canonical_and_has_stable_display_text() -> None:
    chord = HotkeyChord("PAGE_UP", ctrl=True, shift=True)

    assert chord.display_text == "Ctrl+Shift+Page Up"

    with pytest.raises(ValueError, match="uppercase symbolic"):
        HotkeyChord("page_up", ctrl=True)
    with pytest.raises(ValueError, match="uppercase symbolic"):
        HotkeyChord("F12", ctrl=True)


def test_direct_region_action_requires_profile_and_region_identity() -> None:
    with pytest.raises(ValueError, match="requires a Profile and Region"):
        HotkeyBinding(
            id="11111111-1111-4111-8111-111111111111",
            game_profile_id=None,
            region_id=None,
            action=HotkeyAction.TRANSLATE_REGION,
            chord=HotkeyChord("R", ctrl=True),
        )

    with pytest.raises(ValueError, match="Only TRANSLATE_REGION"):
        HotkeyBinding(
            id="11111111-1111-4111-8111-111111111111",
            game_profile_id="22222222-2222-4222-8222-222222222222",
            region_id="33333333-3333-4333-8333-333333333333",
            action=HotkeyAction.TRANSLATE_DEFAULT,
            chord=HotkeyChord("R", ctrl=True),
        )


def test_overlay_editing_action_is_a_regular_global_invocation() -> None:
    invocation = HotkeyInvocation(HotkeyAction.TOGGLE_OVERLAY_EDITING)

    assert invocation.action.value == "TOGGLE_OVERLAY_EDITING"
    assert invocation.region_id is None
