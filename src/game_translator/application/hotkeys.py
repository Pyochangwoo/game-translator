from __future__ import annotations

from dataclasses import dataclass

from game_translator.domain.hotkey import (
    HotkeyAction,
    HotkeyBinding,
    HotkeyChord,
    HotkeyInvocation,
)
from game_translator.domain.profile import GameProfile

HOTKEY_ACTION_LABELS: dict[HotkeyAction, str] = {
    HotkeyAction.TRANSLATE_DEFAULT: "기본 영역 번역",
    HotkeyAction.TRANSLATE_DEFAULT_AND_ADDITIONAL: "기본 + 추가 영역 번역",
    HotkeyAction.TRANSLATE_ALL_ENABLED: "사용 중인 모든 영역 번역",
    HotkeyAction.OPEN_REGION_SELECTOR: "영역 선택 열기",
    HotkeyAction.RESET_CONTEXT: "대화 문맥 초기화",
    HotkeyAction.TOGGLE_OVERLAY: "번역 화면 표시 전환",
    HotkeyAction.TOGGLE_OVERLAY_INTERACTION: "번역 화면 조작 전환",
    HotkeyAction.TOGGLE_OVERLAY_EDITING: "번역 화면 위치·크기 조절",
    HotkeyAction.SHOW_SHORTCUT_HELP: "단축키 도움말",
    HotkeyAction.TRANSLATE_REGION: "지정 영역 번역",
}

DEFAULT_GLOBAL_HOTKEY_BINDINGS = (
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000001",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.TRANSLATE_DEFAULT,
        chord=HotkeyChord("T", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000002",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.TRANSLATE_DEFAULT_AND_ADDITIONAL,
        chord=HotkeyChord("A", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000003",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.TRANSLATE_ALL_ENABLED,
        chord=HotkeyChord("E", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000004",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.OPEN_REGION_SELECTOR,
        chord=HotkeyChord("R", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000005",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.RESET_CONTEXT,
        chord=HotkeyChord("C", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000006",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.TOGGLE_OVERLAY,
        chord=HotkeyChord("O", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000007",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.TOGGLE_OVERLAY_INTERACTION,
        chord=HotkeyChord("I", ctrl=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000009",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.TOGGLE_OVERLAY_EDITING,
        chord=HotkeyChord("M", ctrl=True, alt=True, shift=True),
    ),
    HotkeyBinding(
        id="10000000-0000-4000-8000-000000000008",
        game_profile_id=None,
        region_id=None,
        action=HotkeyAction.SHOW_SHORTCUT_HELP,
        chord=HotkeyChord("H", ctrl=True, shift=True),
    ),
)


class HotkeyRegistryError(ValueError):
    pass


class HotkeyChordConflictError(HotkeyRegistryError):
    def __init__(
        self,
        chord: HotkeyChord,
        first: HotkeyInvocation,
        second: HotkeyInvocation,
    ) -> None:
        super().__init__(f"The hotkey {chord.display_text} is assigned more than once.")
        self.chord = chord
        self.first = first
        self.second = second


@dataclass(frozen=True, slots=True)
class EffectiveHotkeyEntry:
    binding: HotkeyBinding
    invocation: HotkeyInvocation
    action_text: str
    chord_text: str
    scope_text: str

    @property
    def help_text(self) -> str:
        return f"{self.action_text}: {self.chord_text}"


@dataclass(frozen=True, slots=True)
class EffectiveHotkeyRegistry:
    profile_id: str | None
    entries: tuple[EffectiveHotkeyEntry, ...]

    @property
    def help_lines(self) -> tuple[str, ...]:
        return tuple(entry.help_text for entry in self.entries)


@dataclass(frozen=True, slots=True)
class HotkeyConfiguration:
    global_bindings: tuple[HotkeyBinding, ...]
    profile_bindings: tuple[HotkeyBinding, ...]
    effective: EffectiveHotkeyRegistry


def validate_hotkey_scope(
    profile_id: str | None,
    bindings: tuple[HotkeyBinding, ...],
) -> None:
    if not isinstance(bindings, tuple):
        raise TypeError("bindings must be a tuple.")
    if any(not isinstance(binding, HotkeyBinding) for binding in bindings):
        raise TypeError("bindings must contain HotkeyBinding values.")
    if any(binding.game_profile_id != profile_id for binding in bindings):
        raise HotkeyRegistryError("Every binding must belong to the requested scope.")
    identities = tuple(_binding_identity(binding) for binding in bindings)
    if len(identities) != len(set(identities)):
        raise HotkeyRegistryError("A hotkey action may appear only once in its scope.")


def resolve_effective_hotkeys(
    global_bindings: tuple[HotkeyBinding, ...],
    profile: GameProfile | None = None,
    profile_bindings: tuple[HotkeyBinding, ...] = (),
) -> EffectiveHotkeyRegistry:
    validate_hotkey_scope(None, global_bindings)
    profile_id = None if profile is None else profile.id
    validate_hotkey_scope(profile_id, profile_bindings)
    if profile is None and profile_bindings:
        raise HotkeyRegistryError("Profile bindings require an active Profile.")

    selected: dict[HotkeyAction, HotkeyBinding] = {
        binding.action: binding for binding in global_bindings
    }
    direct_region_bindings: list[HotkeyBinding] = []
    if profile is not None:
        for binding in profile_bindings:
            if binding.action is HotkeyAction.TRANSLATE_REGION:
                region = profile.region(binding.region_id or "")
                if region is None or not region.enabled:
                    raise HotkeyRegistryError(
                        "A direct Region hotkey must refer to an enabled Region "
                        "in the same Profile."
                    )
                direct_region_bindings.append(binding)
            else:
                selected[binding.action] = binding

    ordered_bindings = [
        selected[action]
        for action in HotkeyAction
        if action is not HotkeyAction.TRANSLATE_REGION and action in selected
    ]
    if profile is not None:
        region_order = {region.id: index for index, region in enumerate(profile.regions)}
        direct_region_bindings.sort(
            key=lambda binding: (region_order[binding.region_id or ""], binding.id)
        )
        ordered_bindings.extend(direct_region_bindings)

    entries: list[EffectiveHotkeyEntry] = []
    chord_owners: dict[HotkeyChord, HotkeyInvocation] = {}
    for binding in ordered_bindings:
        if not binding.enabled:
            continue
        invocation = HotkeyInvocation(binding.action, binding.region_id)
        previous = chord_owners.get(binding.chord)
        if previous is not None:
            raise HotkeyChordConflictError(binding.chord, previous, invocation)
        chord_owners[binding.chord] = invocation
        action_text = HOTKEY_ACTION_LABELS[binding.action]
        if binding.region_id is not None and profile is not None:
            region = profile.region(binding.region_id)
            if region is None:  # guarded above; keeps type narrowing explicit
                raise HotkeyRegistryError("The direct Region hotkey is stale.")
            action_text = f"{region.name} 영역 번역"
        entries.append(
            EffectiveHotkeyEntry(
                binding=binding,
                invocation=invocation,
                action_text=action_text,
                chord_text=binding.chord.display_text,
                scope_text=(
                    "전체 창"
                    if binding.game_profile_id is None
                    else "현재 창 Profile"
                ),
            )
        )
    return EffectiveHotkeyRegistry(profile_id=profile_id, entries=tuple(entries))


def _binding_identity(binding: HotkeyBinding) -> tuple[HotkeyAction, str | None]:
    return (
        binding.action,
        binding.region_id
        if binding.action is HotkeyAction.TRANSLATE_REGION
        else None,
    )


__all__ = [
    "DEFAULT_GLOBAL_HOTKEY_BINDINGS",
    "HOTKEY_ACTION_LABELS",
    "EffectiveHotkeyEntry",
    "EffectiveHotkeyRegistry",
    "HotkeyChordConflictError",
    "HotkeyConfiguration",
    "HotkeyRegistryError",
    "resolve_effective_hotkeys",
    "validate_hotkey_scope",
]
