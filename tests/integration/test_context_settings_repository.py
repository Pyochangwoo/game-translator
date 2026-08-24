from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from game_translator.domain.context import ContextSettings
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyContextSettingsRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    downgrade_database,
    initialize_database,
)
from game_translator.infrastructure.persistence.models import ContextSettingsRecord

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
MISSING_PROFILE_ID = "22222222-2222-4222-8222-222222222222"
SETTINGS_ID = "33333333-3333-4333-8333-333333333333"
REGION_ID = "44444444-4444-4444-8444-444444444444"


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, tzinfo=UTC)
    region = OcrRegion(
        id=REGION_ID,
        name="Dialogue",
        region_type=RegionType.DIALOGUE,
        rect=NormalizedRect(0, 0.5, 1, 0.5),
        enabled=True,
        is_additional_target=False,
        ocr_options=OcrRecognitionOptions(),
        context_enabled=True,
    )
    return GameProfile(
        id=PROFILE_ID,
        game_id="55555555-5555-4555-8555-555555555555",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game", r"\AGame\Z"),
        default_region_id=REGION_ID,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def _repository(tmp_path, name: str = "context-settings.db"):
    engine = create_sqlite_engine(tmp_path / name)
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    return engine, SqlAlchemyContextSettingsRepository(
        engine,
        id_factory=lambda: SETTINGS_ID,
    )


def test_repository_defaults_round_trip_replace_delete_and_profile_cascade(
    tmp_path,
) -> None:
    engine, repository = _repository(tmp_path)

    assert repository.load(PROFILE_ID) == ContextSettings()

    first = ContextSettings(
        enabled=False,
        previous_sentence_count=1,
        token_budget=300,
        include_previous_translation=True,
        inactivity_reset_minutes=15,
    )
    replacement = ContextSettings(
        enabled=True,
        previous_sentence_count=10,
        token_budget=1_200,
        include_previous_translation=False,
        inactivity_reset_minutes=0,
    )
    repository.save(PROFILE_ID, first)
    repository.save(PROFILE_ID, replacement)

    assert repository.load(PROFILE_ID) == replacement
    with engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(ContextSettingsRecord)
        ) == 1
        assert connection.scalar(select(ContextSettingsRecord.id)) == SETTINGS_ID

    assert repository.delete(PROFILE_ID) is True
    assert repository.delete(PROFILE_ID) is False
    assert repository.load(PROFILE_ID) == ContextSettings()

    repository.save(PROFILE_ID, first)
    assert SqlAlchemyProfileRepository(engine).delete(PROFILE_ID) is True
    with engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(ContextSettingsRecord)
        ) == 0
    engine.dispose()


def test_atomic_replace_keeps_previous_snapshot_when_update_fails(tmp_path) -> None:
    engine, repository = _repository(tmp_path, "context-rollback.db")
    previous = ContextSettings(previous_sentence_count=1, token_budget=300)
    repository.save(PROFILE_ID, previous)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TRIGGER reject_context_replace
                BEFORE UPDATE ON context_settings
                WHEN NEW.token_budget = 400
                BEGIN
                    SELECT RAISE(ABORT, 'injected context settings failure');
                END
                """
            )
        )

    with pytest.raises(IntegrityError, match="injected context settings failure"):
        repository.save(
            PROFILE_ID,
            ContextSettings(previous_sentence_count=3, token_budget=400),
        )

    assert repository.load(PROFILE_ID) == previous
    engine.dispose()


def test_save_requires_an_existing_profile_and_preserves_empty_table(tmp_path) -> None:
    engine, repository = _repository(tmp_path, "context-missing-profile.db")

    with pytest.raises(ValueError, match="must already exist"):
        repository.save(MISSING_PROFILE_ID, ContextSettings())

    with engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(ContextSettingsRecord)
        ) == 0
    engine.dispose()


def test_context_settings_migration_downgrades_and_reupgrades(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "context-migration.db")
    initialize_database(engine)
    assert inspect(engine).has_table("context_settings")

    downgrade_database(engine, "0005_phase9_overlay_settings")
    assert not inspect(engine).has_table("context_settings")
    assert inspect(engine).has_table("overlay_settings")

    initialize_database(engine)
    assert inspect(engine).has_table("context_settings")
    engine.dispose()
