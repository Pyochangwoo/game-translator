from __future__ import annotations

from uuid import UUID

from sqlalchemy import Engine, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from game_translator.domain.models import NormalizedRect
from game_translator.domain.overlay import OverlayMode, OverlaySettings, OverlayType
from game_translator.infrastructure.persistence.models import (
    GameProfileRecord,
    OverlaySettingsRecord,
)


def _profile_id(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("profile_id must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError("profile_id must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("profile_id must be a non-nil canonical UUID.")
    return value


class SqlAlchemyOverlaySettingsRepository:
    def __init__(self, engine: Engine) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        self._engine = engine

    def get(
        self,
        profile_id: str,
        overlay_type: OverlayType = OverlayType.TRANSLATION,
    ) -> OverlaySettings | None:
        resolved_profile_id = _profile_id(profile_id)
        if not isinstance(overlay_type, OverlayType):
            raise TypeError("overlay_type must be OverlayType.")
        with Session(self._engine) as session:
            record = session.scalar(
                select(OverlaySettingsRecord)
                .where(
                    OverlaySettingsRecord.game_profile_id
                    == resolved_profile_id
                )
                .where(OverlaySettingsRecord.overlay_type == overlay_type.value)
            )
            return None if record is None else _settings_from_record(record)

    def save(self, settings: OverlaySettings) -> None:
        if not isinstance(settings, OverlaySettings):
            raise TypeError("settings must be OverlaySettings.")
        values = _record_values(settings)
        with self._engine.begin() as connection:
            profile_exists = connection.scalar(
                select(GameProfileRecord.id).where(
                    GameProfileRecord.id == settings.profile_id
                )
            )
            if profile_exists is None:
                raise ValueError("Overlay settings require an existing Profile.")
            existing_id = connection.scalar(
                select(OverlaySettingsRecord.id)
                .where(
                    OverlaySettingsRecord.game_profile_id
                    == settings.profile_id
                )
                .where(
                    OverlaySettingsRecord.overlay_type
                    == settings.overlay_type.value
                )
            )
            if existing_id is not None and existing_id != settings.id:
                raise ValueError(
                    "Overlay settings identity cannot change for a Profile and type."
                )
            statement = sqlite_insert(OverlaySettingsRecord).values(**values)
            connection.execute(
                statement.on_conflict_do_update(
                    index_elements=[
                        OverlaySettingsRecord.game_profile_id,
                        OverlaySettingsRecord.overlay_type,
                    ],
                    set_={
                        "enabled": statement.excluded.enabled,
                        "activation_mode": statement.excluded.activation_mode,
                        "x": statement.excluded.x,
                        "y": statement.excluded.y,
                        "width": statement.excluded.width,
                        "height": statement.excluded.height,
                        "opacity": statement.excluded.opacity,
                        "locked": statement.excluded.locked,
                    },
                )
            )


def _record_values(settings: OverlaySettings) -> dict[str, object]:
    return {
        "id": settings.id,
        "game_profile_id": settings.profile_id,
        "overlay_type": settings.overlay_type.value,
        "enabled": settings.enabled,
        "activation_mode": settings.mode.value,
        "x": settings.rect.x,
        "y": settings.rect.y,
        "width": settings.rect.width,
        "height": settings.rect.height,
        "opacity": settings.opacity,
        "locked": settings.locked,
    }


def _settings_from_record(record: OverlaySettingsRecord) -> OverlaySettings:
    mode = OverlayMode(record.activation_mode)
    if bool(record.enabled) != (mode is not OverlayMode.DISABLED):
        raise ValueError("Stored Overlay enabled state conflicts with its mode.")
    return OverlaySettings(
        id=record.id,
        profile_id=record.game_profile_id,
        overlay_type=OverlayType(record.overlay_type),
        mode=mode,
        rect=NormalizedRect(
            x=record.x,
            y=record.y,
            width=record.width,
            height=record.height,
        ),
        opacity=record.opacity,
        locked=record.locked,
    )


__all__ = ["SqlAlchemyOverlaySettingsRepository"]
