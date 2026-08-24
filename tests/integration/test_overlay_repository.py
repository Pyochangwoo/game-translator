from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from game_translator.application.use_cases.manage_overlay import (
    DEFAULT_TRANSLATION_OVERLAY_RECT,
    ManageOverlaySettings,
)
from game_translator.domain.models import NormalizedRect, RegionType
from game_translator.domain.ocr import OcrRecognitionOptions
from game_translator.domain.overlay import OverlayMode
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyOverlaySettingsRepository,
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    initialize_database,
)
from game_translator.infrastructure.persistence.models import OverlaySettingsRecord

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
OVERLAY_ID = "22222222-2222-4222-8222-222222222222"
REGION_ID = "33333333-3333-4333-8333-333333333333"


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
        game_id="44444444-4444-4444-8444-444444444444",
        game_name="Game",
        name="Profile",
        matcher=WindowMatcher("Game.exe", "Game", r"\AGame\Z"),
        default_region_id=REGION_ID,
        regions=(region,),
        created_at=now,
        updated_at=now,
    )


def test_overlay_settings_create_update_restore_and_profile_cascade(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "overlay.db")
    initialize_database(engine)
    profiles = SqlAlchemyProfileRepository(engine)
    profiles.save(_profile())
    repository = SqlAlchemyOverlaySettingsRepository(engine)
    manager = ManageOverlaySettings(repository, id_factory=lambda: OVERLAY_ID)

    created = manager.get_or_create(PROFILE_ID)
    assert created.id == OVERLAY_ID
    assert created.mode is OverlayMode.VISIBLE
    assert created.rect == DEFAULT_TRANSLATION_OVERLAY_RECT

    edited = replace(
        created,
        mode=OverlayMode.EDITING,
        rect=NormalizedRect(0.2, 0.1, 0.6, 0.4),
        opacity=0.75,
        locked=False,
    )
    persisted = replace(edited, mode=OverlayMode.VISIBLE, locked=True)
    assert manager.save(edited) == persisted
    assert repository.get(PROFILE_ID) == persisted
    assert manager.get_or_create(PROFILE_ID) == persisted

    assert profiles.delete(PROFILE_ID)
    with engine.connect() as connection:
        assert connection.scalar(
            select(func.count()).select_from(OverlaySettingsRecord)
        ) == 0
    engine.dispose()


def test_overlay_disabled_mode_round_trips_consistent_enabled_column(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "overlay-disabled.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    repository = SqlAlchemyOverlaySettingsRepository(engine)
    manager = ManageOverlaySettings(repository, id_factory=lambda: OVERLAY_ID)
    disabled = replace(
        manager.get_or_create(PROFILE_ID),
        mode=OverlayMode.DISABLED,
    )

    repository.save(disabled)

    assert repository.get(PROFILE_ID) == disabled
    with engine.connect() as connection:
        record = connection.execute(
            select(
                OverlaySettingsRecord.enabled,
                OverlaySettingsRecord.activation_mode,
            )
        ).one()
        assert record == (False, "DISABLED")
    engine.dispose()


def test_overlay_upsert_rejects_identity_replacement(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "overlay-identity.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    repository = SqlAlchemyOverlaySettingsRepository(engine)
    original = ManageOverlaySettings(
        repository,
        id_factory=lambda: OVERLAY_ID,
    ).get_or_create(PROFILE_ID)

    with pytest.raises(ValueError, match="identity cannot change"):
        repository.save(
            replace(
                original,
                id="55555555-5555-4555-8555-555555555555",
            )
        )

    assert repository.get(PROFILE_ID) == original
    engine.dispose()
