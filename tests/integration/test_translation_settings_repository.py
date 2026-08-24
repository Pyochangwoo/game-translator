from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text

from game_translator.application.translation_settings import (
    TranslationSettingsDefaults,
    parse_glossary_csv,
    with_approved_entry,
)
from game_translator.domain import (
    AiProviderKind,
    GlossaryEntryType,
    GlossaryReviewStatus,
    NormalizedRect,
    OcrRecognitionOptions,
    RegionType,
    new_glossary_record_entry,
)
from game_translator.domain.profile import GameProfile, OcrRegion
from game_translator.domain.translation_settings import (
    BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
    BUNDLED_LOCAL_MODEL_ALIAS,
)
from game_translator.domain.window_matcher import WindowMatcher
from game_translator.infrastructure.persistence import (
    SqlAlchemyProfileRepository,
    SqlAlchemyTranslationSettingsRepository,
    create_sqlite_engine,
    downgrade_database,
    initialize_database,
)

PROFILE_ID = "11111111-1111-4111-8111-111111111111"
REGION_ID = "22222222-2222-4222-8222-222222222222"
GAME_ID = "33333333-3333-4333-8333-333333333333"


def _profile() -> GameProfile:
    now = datetime(2026, 8, 24, tzinfo=UTC)
    region = OcrRegion(
        REGION_ID,
        "Dialogue",
        RegionType.DIALOGUE,
        NormalizedRect(0, 0.5, 1, 0.5),
        True,
        False,
        OcrRecognitionOptions(),
        True,
    )
    return GameProfile(
        PROFILE_ID,
        GAME_ID,
        "Game",
        "Profile",
        WindowMatcher("game.exe", "Game", "Game"),
        REGION_ID,
        (region,),
        now,
        now,
    )


def _repository(tmp_path):
    engine = create_sqlite_engine(tmp_path / "settings.db")
    initialize_database(engine)
    SqlAlchemyProfileRepository(engine).save(_profile())
    return engine, SqlAlchemyTranslationSettingsRepository(engine)


def test_settings_glossary_crud_version_and_prompt_version_are_atomic(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    defaults = TranslationSettingsDefaults(
        "http://127.0.0.1:18080/v1/chat/completions",
        "rosetta",
    )
    created = repository.get_or_create(PROFILE_ID, defaults)
    assert created.fast_ai.max_new_tokens == 64
    assert created.detail_ai.max_new_tokens == 1024
    assert created.glossary.version == 1
    assert repository.get_or_create(PROFILE_ID, defaults) == created

    prompt_saved = repository.save_ai_prompt(
        PROFILE_ID,
        created.fast_ai,
        replace(created.detail_ai, model="detail-model"),
        replace(created.prompt, stage1_custom_prompt="초보자 수준으로 설명"),
    )
    assert prompt_saved.prompt.version == 2
    assert prompt_saved.detail_ai.model == "detail-model"

    entry_id = str(uuid4())
    added = repository.upsert_glossary_entry(
        PROFILE_ID,
        new_glossary_record_entry(
            entry_id=entry_id,
            source="Moon Stone",
            target="달의돌",
            entry_type=GlossaryEntryType.ITEM,
        ),
    )
    assert added.glossary.version == 2
    assert len(added.glossary.snapshot().entries) == 1

    pending = parse_glossary_csv(
        "source,target,entry_type,case_sensitive,priority,notes\n"
        "Mara,마라,CHARACTER,false,5,캐릭터\n"
    )
    imported = repository.import_glossary_entries(PROFILE_ID, pending.entries)
    assert imported.glossary.version == 3
    imported_entry = next(
        record for record in imported.glossary.entries if record.entry.source == "Mara"
    )
    assert imported_entry.review_status is GlossaryReviewStatus.PENDING
    assert len(imported.glossary.snapshot().entries) == 1

    approved = repository.upsert_glossary_entry(
        PROFILE_ID,
        with_approved_entry(imported_entry),
    )
    assert approved.glossary.version == 4
    assert len(approved.glossary.snapshot().entries) == 2

    deleted = repository.delete_glossary_entry(PROFILE_ID, entry_id)
    assert deleted.glossary.version == 5
    assert len(deleted.glossary.entries) == 1
    engine.dispose()


def test_bundled_provider_kind_roundtrips_for_both_profile_stages(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    created = repository.get_or_create(
        PROFILE_ID,
        TranslationSettingsDefaults(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
            provider=AiProviderKind.LOCAL_BUNDLED,
        ),
    )

    assert created.fast_ai.provider is AiProviderKind.LOCAL_BUNDLED
    assert created.detail_ai.provider is AiProviderKind.LOCAL_BUNDLED
    reloaded = repository.load(PROFILE_ID)
    assert reloaded is not None
    assert reloaded.fast_ai.provider is AiProviderKind.LOCAL_BUNDLED
    assert reloaded.detail_ai.provider is AiProviderKind.LOCAL_BUNDLED
    engine.dispose()


def test_bundled_provider_downgrade_converts_to_external_ownership(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    repository.get_or_create(
        PROFILE_ID,
        TranslationSettingsDefaults(
            BUNDLED_LOCAL_CHAT_COMPLETIONS_URL,
            BUNDLED_LOCAL_MODEL_ALIAS,
            provider=AiProviderKind.LOCAL_BUNDLED,
        ),
    )

    downgrade_database(engine, "0011_phase15_translation_settings")
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT DISTINCT provider FROM ai_profiles")
        ).scalars().all() == [AiProviderKind.OPENAI_COMPATIBLE.value]

    initialize_database(engine)
    reloaded = SqlAlchemyTranslationSettingsRepository(engine).load(PROFILE_ID)
    assert reloaded is not None
    assert reloaded.fast_ai.provider is AiProviderKind.OPENAI_COMPATIBLE
    assert reloaded.detail_ai.provider is AiProviderKind.OPENAI_COMPATIBLE
    assert reloaded.fast_ai.base_url == BUNDLED_LOCAL_CHAT_COMPLETIONS_URL
    assert reloaded.fast_ai.model == BUNDLED_LOCAL_MODEL_ALIAS
    engine.dispose()


def test_duplicate_glossary_import_rolls_back_without_version_bump(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    defaults = TranslationSettingsDefaults(
        "http://127.0.0.1:18080/v1/chat/completions",
        "rosetta",
    )
    created = repository.get_or_create(PROFILE_ID, defaults)
    duplicate_csv = (
        "source,target,entry_type,case_sensitive,priority,notes\n"
        "Mara,마라,CHARACTER,false,1,\n"
        "MARA,마라2,CHARACTER,false,1,\n"
    )
    preview = parse_glossary_csv(duplicate_csv)
    with pytest.raises(ValueError, match="duplicate"):
        repository.import_glossary_entries(PROFILE_ID, preview.entries)
    assert repository.load(PROFILE_ID).glossary.version == created.glossary.version  # type: ignore[union-attr]
    engine.dispose()


def test_profile_delete_cascades_phase15_settings(tmp_path) -> None:
    engine, repository = _repository(tmp_path)
    repository.get_or_create(
        PROFILE_ID,
        TranslationSettingsDefaults(
            "http://127.0.0.1:18080/v1/chat/completions",
            "rosetta",
        ),
    )

    assert SqlAlchemyProfileRepository(engine).delete(PROFILE_ID) is True

    with engine.connect() as connection:
        for table_name in (
            "profile_translation_settings",
            "ai_profiles",
            "prompt_profiles",
            "glossaries",
            "glossary_entries",
        ):
            count = connection.exec_driver_sql(
                f'SELECT COUNT(*) FROM "{table_name}"'
            ).scalar_one()
            assert count == 0
    engine.dispose()


def test_phase15_tables_downgrade_and_reupgrade(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "migration.db")
    initialize_database(engine)
    tables = {
        "ai_profiles",
        "prompt_profiles",
        "profile_translation_settings",
        "glossaries",
        "glossary_entries",
    }
    assert tables.issubset(set(inspect(engine).get_table_names()))
    downgrade_database(engine, "0010_phase14_translation_cache")
    assert tables.isdisjoint(set(inspect(engine).get_table_names()))
    initialize_database(engine)
    assert tables.issubset(set(inspect(engine).get_table_names()))
    engine.dispose()
