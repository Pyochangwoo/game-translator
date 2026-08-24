import shutil
import subprocess
import sys
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from game_translator.infrastructure.logging import configure_logging
from game_translator.infrastructure.persistence import (
    create_sqlite_engine,
    downgrade_database,
    initialize_database,
)
from game_translator.infrastructure.persistence.models import Base

MIGRATION_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "src"
    / "game_translator"
    / "infrastructure"
    / "persistence"
    / "migrations"
)


def test_sqlite_foundation_enables_safety_pragmas_and_metadata(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "game-translator.db")
    initialize_database(engine)
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert connection.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
        assert connection.execute(text("PRAGMA busy_timeout")).scalar_one() == 5000
        value = connection.execute(
            text("SELECT value FROM app_metadata WHERE key='schema_foundation'")
        ).scalar_one()
        assert value == "1"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "0013_phase12c_overlay_edit_hotkey"
        )
    engine.dispose()


def test_migration_does_not_disable_application_logging(tmp_path) -> None:
    logging_runtime = configure_logging(tmp_path / "logs")
    engine = create_sqlite_engine(tmp_path / "learning.db")
    initialize_database(engine)
    logging_runtime.logger.info("logging remains enabled")
    logging_runtime.close()
    engine.dispose()
    content = (tmp_path / "logs" / "game-translator.log").read_text(encoding="utf-8")
    assert "logging remains enabled" in content


def test_packaged_migration_root_upgrades_without_repository_resources(tmp_path) -> None:
    packaged_migrations = tmp_path / "install" / "resources" / "migrations"
    shutil.copytree(
        MIGRATION_SOURCE,
        packaged_migrations,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    engine = create_sqlite_engine(tmp_path / "packaged.db")

    initialize_database(engine, migration_root=packaged_migrations)

    with engine.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "0013_phase12c_overlay_edit_hotkey"
        )
    engine.dispose()


def test_foundation_downgrades_and_reupgrades_without_schema_drift(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "round-trip.db")
    initialize_database(engine)

    with engine.connect() as connection:
        migration_context = MigrationContext.configure(connection)
        assert compare_metadata(migration_context, Base.metadata) == []

    downgrade_database(engine)
    assert not inspect(engine).has_table("app_metadata")

    initialize_database(engine)
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT value FROM app_metadata WHERE key='schema_foundation'")
        ).scalar_one() == "1"
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            "0013_phase12c_overlay_edit_hotkey"
        )
    engine.dispose()


def test_phase12a_text_source_tables_downgrade_and_reupgrade(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "text-sources.db")
    initialize_database(engine)
    inspector = inspect(engine)
    assert inspector.has_table("profile_text_sources")
    assert inspector.has_table("region_text_sources")

    downgrade_database(engine, "0006_phase11_context_settings")
    inspector = inspect(engine)
    assert not inspector.has_table("profile_text_sources")
    assert not inspector.has_table("region_text_sources")

    initialize_database(engine)
    inspector = inspect(engine)
    assert inspector.has_table("profile_text_sources")
    assert inspector.has_table("region_text_sources")
    engine.dispose()


def test_phase12b_auto_translation_table_downgrades_and_reupgrades(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "auto-translation.db")
    initialize_database(engine)
    assert inspect(engine).has_table("auto_translation_settings")

    downgrade_database(engine, "0007_phase12a_text_sources")
    assert not inspect(engine).has_table("auto_translation_settings")

    initialize_database(engine)
    assert inspect(engine).has_table("auto_translation_settings")
    engine.dispose()


def test_phase13_learning_tables_downgrade_and_reupgrade(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "learning-history.db")
    initialize_database(engine)
    phase13_tables = {
        "sessions",
        "translation_requests",
        "sentences",
        "learning_items",
        "sentence_learning_items",
        "learning_item_relations",
        "learning_events",
        "performance_metrics",
    }
    assert phase13_tables.issubset(set(inspect(engine).get_table_names()))

    downgrade_database(engine, "0008_phase12b_auto_translation")
    assert phase13_tables.isdisjoint(set(inspect(engine).get_table_names()))

    initialize_database(engine)
    assert phase13_tables.issubset(set(inspect(engine).get_table_names()))
    engine.dispose()


def test_phase14_cache_table_downgrades_and_reupgrades(tmp_path) -> None:
    engine = create_sqlite_engine(tmp_path / "translation-cache.db")
    initialize_database(engine)
    assert inspect(engine).has_table("translation_cache")

    downgrade_database(engine, "0009_phase13_learning")
    assert not inspect(engine).has_table("translation_cache")

    initialize_database(engine)
    assert inspect(engine).has_table("translation_cache")
    engine.dispose()


def test_concurrent_first_start_serializes_the_foundation_migration(tmp_path) -> None:
    database_path = tmp_path / "concurrent-start.db"
    start_signal = tmp_path / "start-migrations"
    worker_script = """
import sys
from pathlib import Path
from time import monotonic, sleep
from game_translator.infrastructure.persistence import create_sqlite_engine, initialize_database

database_path = Path(sys.argv[1])
start_signal = Path(sys.argv[2])
deadline = monotonic() + 10
while not start_signal.exists():
    if monotonic() >= deadline:
        raise TimeoutError("migration start signal was not created")
    sleep(0.005)
engine = create_sqlite_engine(database_path)
try:
    initialize_database(engine)
finally:
    engine.dispose()
"""
    processes = tuple(
        subprocess.Popen(
            [sys.executable, "-c", worker_script, str(database_path), str(start_signal)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    )
    start_signal.touch()
    for process in processes:
        _stdout, stderr = process.communicate(timeout=15)
        assert process.returncode == 0, stderr

    engine = create_sqlite_engine(database_path)
    try:
        with engine.connect() as connection:
            assert connection.execute(
                text("SELECT value FROM app_metadata WHERE key='schema_foundation'")
            ).scalar_one() == "1"
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0013_phase12c_overlay_edit_hotkey"
    finally:
        engine.dispose()
