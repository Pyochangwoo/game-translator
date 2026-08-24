from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from time import monotonic, sleep

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event

MIGRATIONS_PACKAGE = "game_translator.infrastructure.persistence.migrations"


def create_sqlite_engine(database_path: Path) -> Engine:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{database_path.as_posix()}",
        future=True,
        connect_args={"timeout": 5.0},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA foreign_keys=ON")
            deadline = monotonic() + 5
            while True:
                try:
                    cursor.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as error:
                    if "locked" not in str(error).casefold() or monotonic() >= deadline:
                        raise
                    sleep(0.02)
        finally:
            cursor.close()

    return engine


@contextmanager
def _alembic_config(migration_root: Path | None = None) -> Iterator[Config]:
    if migration_root is not None:
        if not isinstance(migration_root, Path):
            raise TypeError("migration_root must be Path or None.")
        if not migration_root.is_absolute():
            raise ValueError("migration_root must be an absolute path.")
        if not migration_root.is_dir():
            raise FileNotFoundError(f"Migration resource directory is missing: {migration_root}")
        config = Config()
        config.set_main_option("script_location", str(migration_root))
        yield config
        return

    migration_resources = resources.files(MIGRATIONS_PACKAGE)
    with resources.as_file(migration_resources) as migration_path:
        config = Config()
        config.set_main_option("script_location", str(migration_path))
        yield config


def _run_migration_command(
    engine: Engine,
    operation: str,
    revision: str,
    *,
    migration_root: Path | None = None,
) -> None:
    with _alembic_config(migration_root) as config, engine.connect() as connection:
        # Alembic's SQLite DDL mode is non-transactional, so a deferred transaction
        # allows two freshly started app processes to observe an empty revision and
        # both create the same table. BEGIN IMMEDIATE serializes that first upgrade.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        config.attributes["connection"] = connection
        try:
            if operation == "upgrade":
                command.upgrade(config, revision)
            else:
                command.downgrade(config, revision)
        except BaseException:
            connection.rollback()
            raise
        connection.commit()


def initialize_database(engine: Engine, *, migration_root: Path | None = None) -> None:
    _run_migration_command(engine, "upgrade", "head", migration_root=migration_root)


def downgrade_database(
    engine: Engine,
    revision: str = "base",
    *,
    migration_root: Path | None = None,
) -> None:
    _run_migration_command(
        engine,
        "downgrade",
        revision,
        migration_root=migration_root,
    )
