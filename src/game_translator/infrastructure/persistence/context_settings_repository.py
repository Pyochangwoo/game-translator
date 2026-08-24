from __future__ import annotations

from collections.abc import Callable
from uuid import UUID, uuid4

from sqlalchemy import Engine, delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from game_translator.domain.context import ContextSettings
from game_translator.infrastructure.persistence.models import (
    ContextSettingsRecord,
    GameProfileRecord,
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


class SqlAlchemyContextSettingsRepository:
    """SQLite-backed Profile settings; sentence history never crosses this adapter."""

    def __init__(
        self,
        engine: Engine,
        *,
        id_factory: Callable[[], object] = uuid4,
    ) -> None:
        if not isinstance(engine, Engine):
            raise TypeError("engine must be a SQLAlchemy Engine.")
        if not callable(id_factory):
            raise TypeError("id_factory must be callable.")
        self._engine = engine
        self._id_factory = id_factory

    def load(self, game_profile_id: str) -> ContextSettings:
        profile_id = _canonical_uuid(game_profile_id, "game_profile_id")
        with Session(self._engine) as session:
            record = session.scalar(
                select(ContextSettingsRecord).where(
                    ContextSettingsRecord.game_profile_id == profile_id
                )
            )
        if record is None:
            return ContextSettings()
        return ContextSettings(
            enabled=record.enabled,
            previous_sentence_count=record.previous_sentence_count,
            token_budget=record.token_budget,
            include_previous_translation=record.include_previous_translation,
            inactivity_reset_minutes=record.inactivity_reset_minutes,
        )

    def save(self, game_profile_id: str, settings: ContextSettings) -> None:
        profile_id = _canonical_uuid(game_profile_id, "game_profile_id")
        if not isinstance(settings, ContextSettings):
            raise TypeError("settings must be ContextSettings.")
        with self._engine.begin() as connection:
            profile_exists = connection.scalar(
                select(GameProfileRecord.id).where(GameProfileRecord.id == profile_id)
            )
            if profile_exists is None:
                raise ValueError("The Context settings Profile must already exist.")

            statement = sqlite_insert(ContextSettingsRecord).values(
                id=self._new_id(),
                game_profile_id=profile_id,
                enabled=settings.enabled,
                previous_sentence_count=settings.previous_sentence_count,
                token_budget=settings.token_budget,
                include_previous_translation=settings.include_previous_translation,
                inactivity_reset_minutes=settings.inactivity_reset_minutes,
            )
            connection.execute(
                statement.on_conflict_do_update(
                    index_elements=[ContextSettingsRecord.game_profile_id],
                    set_={
                        "enabled": statement.excluded.enabled,
                        "previous_sentence_count": (
                            statement.excluded.previous_sentence_count
                        ),
                        "token_budget": statement.excluded.token_budget,
                        "include_previous_translation": (
                            statement.excluded.include_previous_translation
                        ),
                        "inactivity_reset_minutes": (
                            statement.excluded.inactivity_reset_minutes
                        ),
                    },
                )
            )

    def delete(self, game_profile_id: str) -> bool:
        profile_id = _canonical_uuid(game_profile_id, "game_profile_id")
        with self._engine.begin() as connection:
            result = connection.execute(
                delete(ContextSettingsRecord).where(
                    ContextSettingsRecord.game_profile_id == profile_id
                )
            )
        return result.rowcount == 1

    def _new_id(self) -> str:
        return _canonical_uuid(str(self._id_factory()), "id_factory result")


__all__ = ["SqlAlchemyContextSettingsRepository"]
