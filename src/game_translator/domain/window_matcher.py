from __future__ import annotations

import re
from dataclasses import dataclass

from game_translator.domain.models import GameWindow

_MELONDS_DYNAMIC_TITLE = re.compile(
    r"\A(?:(?P<window_slot>\[w\d+\])\s+)?"
    r"\[\d+/\d+\]\s+(?P<stable_title>melonDS(?:\s+.+)?)\Z",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WindowMatcher:
    process_name: str
    window_class: str
    title_pattern: str

    @classmethod
    def from_window(cls, window: GameWindow) -> WindowMatcher:
        process_name = window.process_name.strip()
        window_class = window.window_class.strip()
        title = window.title.strip()
        if not process_name or not window_class or not title:
            raise ValueError("선택한 창에는 Process, Class, Title 정보가 모두 필요합니다.")
        dynamic_title = (
            _MELONDS_DYNAMIC_TITLE.fullmatch(title)
            if process_name.casefold() == "melonds.exe"
            else None
        )
        if dynamic_title is None:
            title_pattern = rf"\A{re.escape(title)}\Z"
        else:
            window_slot = dynamic_title.group("window_slot")
            slot_pattern = "" if window_slot is None else rf"{re.escape(window_slot)}\s+"
            title_pattern = (
                rf"\A{slot_pattern}\[\d+/\d+\]\s+"
                rf"{re.escape(dynamic_title.group('stable_title'))}\Z"
            )
        return cls(
            process_name=process_name,
            window_class=window_class,
            title_pattern=title_pattern,
        )

    def matches_stable_identity(self, window: GameWindow) -> bool:
        """Match reusable process/class identity without consulting the title."""
        if (
            self.process_name
            and self.process_name.casefold() != window.process_name.casefold()
        ):
            return False
        return not self.window_class or (
            self.window_class.casefold() == window.window_class.casefold()
        )

    def matches(self, window: GameWindow) -> bool:
        if not self.matches_stable_identity(window):
            return False
        if self.title_pattern:
            try:
                if re.search(self.title_pattern, window.title, re.IGNORECASE) is None:
                    return False
            except re.error as error:
                raise ValueError("창 제목 정규식이 올바르지 않습니다.") from error
        return True
