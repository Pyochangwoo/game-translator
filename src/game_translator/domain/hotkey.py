from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class HotkeyAction(StrEnum):
    TRANSLATE_DEFAULT = "TRANSLATE_DEFAULT"
    TRANSLATE_DEFAULT_AND_ADDITIONAL = "TRANSLATE_DEFAULT_AND_ADDITIONAL"
    TRANSLATE_ALL_ENABLED = "TRANSLATE_ALL_ENABLED"
    OPEN_REGION_SELECTOR = "OPEN_REGION_SELECTOR"
    RESET_CONTEXT = "RESET_CONTEXT"
    TOGGLE_OVERLAY = "TOGGLE_OVERLAY"
    TOGGLE_OVERLAY_INTERACTION = "TOGGLE_OVERLAY_INTERACTION"
    TOGGLE_OVERLAY_EDITING = "TOGGLE_OVERLAY_EDITING"
    SHOW_SHORTCUT_HELP = "SHOW_SHORTCUT_HELP"
    TRANSLATE_REGION = "TRANSLATE_REGION"


_NAMED_KEYS = frozenset(
    {
        "BACKSPACE",
        "TAB",
        "ENTER",
        "PAUSE",
        "CAPS_LOCK",
        "ESCAPE",
        "SPACE",
        "PAGE_UP",
        "PAGE_DOWN",
        "END",
        "HOME",
        "LEFT",
        "UP",
        "RIGHT",
        "DOWN",
        "INSERT",
        "DELETE",
        "NUM_LOCK",
        "SCROLL_LOCK",
    }
)
SUPPORTED_HOTKEY_KEYS = frozenset(
    {
        *(chr(code) for code in range(ord("A"), ord("Z") + 1)),
        *(str(number) for number in range(10)),
        *(f"F{number}" for number in range(1, 25) if number != 12),
        *_NAMED_KEYS,
    }
)


def _canonical_uuid(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError(f"{field_name} must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError(f"{field_name} must be a non-nil canonical UUID.")
    return value


@dataclass(frozen=True, slots=True)
class HotkeyChord:
    key: str
    ctrl: bool = False
    alt: bool = False
    shift: bool = False
    win: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.key, str):
            raise TypeError("key must be a string.")
        if self.key not in SUPPORTED_HOTKEY_KEYS:
            raise ValueError("key must be a supported uppercase symbolic key.")
        for name, value in (
            ("ctrl", self.ctrl),
            ("alt", self.alt),
            ("shift", self.shift),
            ("win", self.win),
        ):
            if not isinstance(value, bool):
                raise TypeError(f"{name} must be a boolean.")

    @property
    def display_text(self) -> str:
        parts = []
        if self.ctrl:
            parts.append("Ctrl")
        if self.alt:
            parts.append("Alt")
        if self.shift:
            parts.append("Shift")
        if self.win:
            parts.append("Win")
        parts.append(self.key.replace("_", " ").title())
        if len(self.key) == 1 or (
            self.key.startswith("F") and self.key[1:].isdigit()
        ):
            parts[-1] = self.key
        return "+".join(parts)


@dataclass(frozen=True, slots=True)
class HotkeyBinding:
    id: str
    game_profile_id: str | None
    region_id: str | None
    action: HotkeyAction
    chord: HotkeyChord
    enabled: bool = True

    def __post_init__(self) -> None:
        _canonical_uuid(self.id, "id")
        if self.game_profile_id is not None:
            _canonical_uuid(self.game_profile_id, "game_profile_id")
        if self.region_id is not None:
            _canonical_uuid(self.region_id, "region_id")
        if not isinstance(self.action, HotkeyAction):
            raise TypeError("action must be HotkeyAction.")
        if not isinstance(self.chord, HotkeyChord):
            raise TypeError("chord must be HotkeyChord.")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean.")
        if self.action is HotkeyAction.TRANSLATE_REGION:
            if self.game_profile_id is None or self.region_id is None:
                raise ValueError(
                    "TRANSLATE_REGION requires a Profile and Region identity."
                )
        elif self.region_id is not None:
            raise ValueError("Only TRANSLATE_REGION may refer to a Region.")


@dataclass(frozen=True, slots=True)
class HotkeyInvocation:
    action: HotkeyAction
    region_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.action, HotkeyAction):
            raise TypeError("action must be HotkeyAction.")
        if self.region_id is not None:
            _canonical_uuid(self.region_id, "region_id")
        if (self.action is HotkeyAction.TRANSLATE_REGION) != (
            self.region_id is not None
        ):
            raise ValueError("Only TRANSLATE_REGION requires a Region identity.")


__all__ = [
    "SUPPORTED_HOTKEY_KEYS",
    "HotkeyAction",
    "HotkeyBinding",
    "HotkeyChord",
    "HotkeyInvocation",
]
