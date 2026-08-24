from __future__ import annotations

from uuid import UUID

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from game_translator.application.hotkeys import validate_hotkey_scope
from game_translator.domain.hotkey import HotkeyAction, HotkeyBinding, HotkeyChord
from game_translator.infrastructure.persistence.models import (
    GameProfileRecord,
    HotkeyBindingRecord,
    OcrRegionRecord,
)


def _scope_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("game_profile_id must be a string UUID or None.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError("game_profile_id must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("game_profile_id must be a non-nil canonical UUID.")
    return value


class SqlAlchemyHotkeyRepository:
    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        self._engine = engine

    def list_for_scope(
        self,
        game_profile_id: str | None,
    ) -> tuple[HotkeyBinding, ...]:
        scope_id = _scope_id(game_profile_id)
        condition = (
            HotkeyBindingRecord.game_profile_id.is_(None)
            if scope_id is None
            else HotkeyBindingRecord.game_profile_id == scope_id
        )
        with Session(self._engine) as session:
            records = session.scalars(
                select(HotkeyBindingRecord)
                .where(condition)
                .order_by(HotkeyBindingRecord.id)
            ).all()
            bindings = tuple(_binding_from_record(record) for record in records)
        action_order = {action: index for index, action in enumerate(HotkeyAction)}
        return tuple(
            sorted(
                bindings,
                key=lambda binding: (
                    action_order[binding.action],
                    binding.region_id or "",
                    binding.id,
                ),
            )
        )

    def replace_scope(
        self,
        game_profile_id: str | None,
        bindings: tuple[HotkeyBinding, ...],
    ) -> None:
        scope_id = _scope_id(game_profile_id)
        validate_hotkey_scope(scope_id, bindings)
        with self._engine.begin() as connection:
            if scope_id is not None:
                exists = connection.scalar(
                    select(GameProfileRecord.id).where(
                        GameProfileRecord.id == scope_id
                    )
                )
                if exists is None:
                    raise ValueError("The hotkey Profile must already exist.")
            for binding in bindings:
                if binding.action is not HotkeyAction.TRANSLATE_REGION:
                    continue
                region_enabled = connection.scalar(
                    select(OcrRegionRecord.enabled)
                    .where(OcrRegionRecord.id == binding.region_id)
                    .where(OcrRegionRecord.game_profile_id == scope_id)
                )
                if region_enabled is not True:
                    raise ValueError(
                        "A direct hotkey must refer to an enabled Region in its Profile."
                    )

            condition = (
                HotkeyBindingRecord.game_profile_id.is_(None)
                if scope_id is None
                else HotkeyBindingRecord.game_profile_id == scope_id
            )
            connection.execute(delete(HotkeyBindingRecord).where(condition))
            if bindings:
                connection.execute(
                    HotkeyBindingRecord.__table__.insert(),
                    [_record_values(binding) for binding in bindings],
                )


def _record_values(binding: HotkeyBinding) -> dict[str, object]:
    return {
        "id": binding.id,
        "game_profile_id": binding.game_profile_id,
        "region_id": binding.region_id,
        "action": binding.action.value,
        "key": binding.chord.key,
        "ctrl": binding.chord.ctrl,
        "alt": binding.chord.alt,
        "shift": binding.chord.shift,
        "win": binding.chord.win,
        "enabled": binding.enabled,
    }


def _binding_from_record(record: HotkeyBindingRecord) -> HotkeyBinding:
    return HotkeyBinding(
        id=record.id,
        game_profile_id=record.game_profile_id,
        region_id=record.region_id,
        action=HotkeyAction(record.action),
        chord=HotkeyChord(
            key=record.key,
            ctrl=record.ctrl,
            alt=record.alt,
            shift=record.shift,
            win=record.win,
        ),
        enabled=record.enabled,
    )


__all__ = ["SqlAlchemyHotkeyRepository"]
