from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.exc import IntegrityError

from game_translator.domain import (
    AutoTranslationSettings,
    GameProfile,
    MelonDsCpu,
    MelonDsEndpoint,
    MelonDsMemoryBinding,
    NormalizedRect,
    OcrModelVariant,
    OcrPreprocessOptions,
    OcrRecognitionOptions,
    OcrRegion,
    RegionTextSource,
    RegionType,
    TextSourceKind,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyProfileRepository,
    create_sqlite_engine,
    downgrade_database,
    initialize_database,
)
from game_translator.infrastructure.persistence.models import (
    GameProfileRecord,
    GameRecord,
    OcrRegionRecord,
    ProfileTextSourceRecord,
    RegionTextSourceRecord,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
GAME_ID = "22222222-2222-4222-8222-222222222222"
DEFAULT_ID = "33333333-3333-4333-8333-333333333333"
CHOICE_ID = "44444444-4444-4444-8444-444444444444"


def _region(
    region_id: str,
    name: str,
    region_type: RegionType,
    *,
    additional: bool,
) -> OcrRegion:
    return OcrRegion(
        id=region_id,
        name=name,
        region_type=region_type,
        rect=NormalizedRect(0.1, 0.2, 0.7, 0.2),
        enabled=True,
        is_additional_target=additional,
        ocr_options=OcrRecognitionOptions(
            model=OcrModelVariant.TINY,
            confidence_threshold=0.35,
            preprocess=OcrPreprocessOptions(
                scale=1.5,
                grayscale=False,
                contrast=1.2,
                threshold=100,
                sharpen=0.5,
            ),
        ),
        context_enabled=region_type is RegionType.DIALOGUE,
    )


def _profile() -> GameProfile:
    now = datetime(2026, 8, 22, 1, tzinfo=UTC)
    return GameProfile(
        id=PROFILE_ID,
        game_id=GAME_ID,
        game_name="Pokémon Insurgence",
        name="Insurgence",
        matcher=WindowMatcher("Game.exe", "RGSS Player", r"\AInsurgence\Z"),
        default_region_id=DEFAULT_ID,
        regions=(
            _region(DEFAULT_ID, "Dialogue", RegionType.DIALOGUE, additional=False),
            _region(CHOICE_ID, "Choice", RegionType.CHOICE, additional=True),
        ),
        created_at=now,
        updated_at=now,
    )


def _melonds_profile() -> GameProfile:
    profile = _profile()
    source = RegionTextSource(
        kind=TextSourceKind.MELONDS_GDB,
        melon_ds=MelonDsMemoryBinding(
            cpu=MelonDsCpu.ARM9,
            address=0x02001234,
            pointer_offsets=(4, -8),
            max_bytes=256,
            decoder_id="utf16le-nul",
            terminator=b"\x00\x00",
        ),
        fallback_to_ocr=True,
    )
    return replace(
        profile,
        regions=(replace(profile.regions[0], text_source=source), profile.regions[1]),
        melon_ds_endpoint=MelonDsEndpoint(
            arm9_port=4_444,
            arm7_port=4_445,
            timeout_ms=175,
            expected_game_identity="AB12",
        ),
    )


def test_profile_repository_round_trips_order_options_active_and_atomic_default_change(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    repository = SqlAlchemyProfileRepository(engine)
    original = replace(
        _profile(),
        auto_translation=AutoTranslationSettings(
            enabled=True,
            poll_interval_ms=120,
            stability_ms=280,
            max_ocr_interval_ms=420,
        ),
    )

    repository.save(original, make_active=True)

    assert repository.get(original.id) == original
    assert repository.list() == (original,)
    assert repository.get_active_profile_id() == original.id

    previous_default = replace(
        original.default_region,
        is_additional_target=True,
    )
    new_default = replace(
        original.regions[1],
        is_additional_target=False,
    )
    updated = replace(
        original,
        default_region_id=new_default.id,
        regions=(new_default, previous_default),
        created_at=datetime(2026, 8, 22, 1, 30, tzinfo=UTC),
        updated_at=datetime(2026, 8, 22, 2, tzinfo=UTC),
    )
    repository.save(updated)
    persisted_updated = replace(updated, created_at=original.created_at)

    assert repository.get(original.id) == persisted_updated
    assert repository.get(original.id).automatic_regions == (new_default, previous_default)  # type: ignore[union-attr]
    with engine.connect() as connection:
        game_created_at = connection.scalar(
            select(GameRecord.created_at).where(GameRecord.id == GAME_ID)
        )
        profile_created_at = connection.scalar(
            select(GameProfileRecord.created_at).where(
                GameProfileRecord.id == PROFILE_ID
            )
        )
        region_rows = connection.execute(
            select(
                OcrRegionRecord.id,
                OcrRegionRecord.display_order,
                OcrRegionRecord.created_at,
                OcrRegionRecord.updated_at,
            ).order_by(OcrRegionRecord.display_order)
        ).all()
    expected_created_at = original.created_at.replace(tzinfo=None)
    assert game_created_at == expected_created_at
    assert profile_created_at == expected_created_at
    assert [(row.id, row.display_order) for row in region_rows] == [
        (CHOICE_ID, 0),
        (DEFAULT_ID, 1),
    ]
    assert all(row.created_at == expected_created_at for row in region_rows)
    assert all(
        row.updated_at == persisted_updated.updated_at.replace(tzinfo=None)
        for row in region_rows
    )

    assert repository.delete(original.id) is True
    assert repository.get_active_profile_id() is None
    assert repository.get(original.id) is None
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(OcrRegionRecord)) == 0
        assert connection.scalar(select(func.count()).select_from(GameRecord)) == 0
    engine.dispose()


def test_profile_and_active_marker_roll_back_together_on_active_write_failure(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TRIGGER reject_active_profile
                BEFORE UPDATE OF value ON app_metadata
                WHEN NEW.key = 'active_game_profile_id' AND NEW.value <> ''
                BEGIN
                    SELECT RAISE(ABORT, 'injected active profile failure');
                END
                """
            )
        )
    repository = SqlAlchemyProfileRepository(engine)

    with pytest.raises(IntegrityError, match="injected active profile failure"):
        repository.save(_profile(), make_active=True)

    assert repository.list() == ()
    assert repository.get_active_profile_id() is None
    with engine.connect() as connection:
        assert connection.scalar(select(func.count()).select_from(GameRecord)) == 0
        assert connection.scalar(select(func.count()).select_from(OcrRegionRecord)) == 0
    engine.dispose()


def test_profile_repository_round_trips_and_removes_optional_text_sources(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    repository = SqlAlchemyProfileRepository(engine)
    engine_profile = _melonds_profile()

    repository.save(engine_profile)

    assert repository.get(engine_profile.id) == engine_profile
    with engine.connect() as connection:
        endpoint = connection.execute(
            select(ProfileTextSourceRecord.expected_game_identity)
        ).one()
        source = connection.execute(
            select(
                RegionTextSourceRecord.cpu,
                RegionTextSourceRecord.pointer_offsets_json.label(
                    "pointer_offsets_json"
                ),
                RegionTextSourceRecord.terminator,
            )
        ).one()
    assert endpoint.expected_game_identity == "AB12"
    assert source.cpu == MelonDsCpu.ARM9.value
    assert source.pointer_offsets_json == "[4,-8]"
    assert source.terminator == b"\x00\x00"

    ocr_profile = replace(
        engine_profile,
        regions=(
            replace(engine_profile.regions[0], text_source=RegionTextSource()),
            engine_profile.regions[1],
        ),
        updated_at=datetime(2026, 8, 22, 2, tzinfo=UTC),
        melon_ds_endpoint=None,
    )
    repository.save(ocr_profile)

    assert repository.get(ocr_profile.id) == ocr_profile
    with engine.connect() as connection:
        assert (
            connection.scalar(select(func.count()).select_from(ProfileTextSourceRecord))
            == 0
        )
        assert (
            connection.scalar(select(func.count()).select_from(RegionTextSourceRecord))
            == 0
        )
    engine.dispose()


def test_text_source_write_failure_rolls_back_the_profile_aggregate(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TRIGGER reject_region_text_source
                BEFORE INSERT ON region_text_sources
                BEGIN
                    SELECT RAISE(ABORT, 'injected text source failure');
                END
                """
            )
        )
    repository = SqlAlchemyProfileRepository(engine)

    with pytest.raises(IntegrityError, match="injected text source failure"):
        repository.save(_melonds_profile())

    assert repository.list() == ()
    with engine.connect() as connection:
        for record in (
            GameRecord,
            GameProfileRecord,
            OcrRegionRecord,
            ProfileTextSourceRecord,
            RegionTextSourceRecord,
        ):
            assert connection.scalar(select(func.count()).select_from(record)) == 0
    engine.dispose()


def test_profile_delete_rolls_back_when_active_marker_cannot_be_cleared(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    repository = SqlAlchemyProfileRepository(engine)
    profile = _profile()
    repository.save(profile, make_active=True)
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TRIGGER reject_active_profile_clear
                BEFORE UPDATE OF value ON app_metadata
                WHEN NEW.key = 'active_game_profile_id' AND NEW.value = ''
                BEGIN
                    SELECT RAISE(ABORT, 'injected active clear failure');
                END
                """
            )
        )

    with pytest.raises(IntegrityError, match="injected active clear failure"):
        repository.delete(profile.id)

    assert repository.get(profile.id) == profile
    assert repository.get_active_profile_id() == profile.id
    engine.dispose()


def test_active_profile_must_exist(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    repository = SqlAlchemyProfileRepository(engine)

    with pytest.raises(ValueError, match="must already exist"):
        repository.set_active_profile_id(PROFILE_ID)

    engine.dispose()


def test_existing_0002_profile_data_upgrades_to_contract_column_names(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    expected = _profile()
    SqlAlchemyProfileRepository(engine).save(expected, make_active=True)

    downgrade_database(engine, "0002_phase7_profiles")
    old_columns = {
        column["name"] for column in inspect(engine).get_columns("ocr_regions")
    }
    assert {"region_type", "preprocess_scale", "confidence_threshold"} <= old_columns

    initialize_database(engine)
    new_columns = {
        column["name"] for column in inspect(engine).get_columns("ocr_regions")
    }
    assert {"type", "ocr_scale", "ocr_confidence_threshold"} <= new_columns
    assert not {"region_type", "preprocess_scale", "confidence_threshold"} & new_columns
    repository = SqlAlchemyProfileRepository(engine)
    assert repository.get(expected.id) == expected
    assert repository.get_active_profile_id() == expected.id
    engine.dispose()


def test_profile_migration_downgrades_with_saved_circular_default_reference(
    tmp_path,
) -> None:
    engine = create_sqlite_engine(tmp_path / "profiles.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())

    downgrade_database(engine)

    inspector = inspect(engine)
    assert not inspector.has_table("ocr_regions")
    assert not inspector.has_table("game_profiles")
    assert not inspector.has_table("games")
    engine.dispose()
