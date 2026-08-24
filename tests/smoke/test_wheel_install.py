from __future__ import annotations

import os
import subprocess
import sys
from email.parser import Parser
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_MIGRATIONS = tuple(
    path.name
    for path in sorted(
        (ROOT / "src/game_translator/infrastructure/persistence/migrations/versions").glob(
            "[0-9][0-9][0-9][0-9]_*.py"
        )
    )
)


def test_installed_wheel_can_run_latest_migration(tmp_path) -> None:
    wheel_dir = tmp_path / "wheelhouse"
    wheel_dir.mkdir()
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--disable-pip-version-check",
            "--no-build-isolation",
            "--no-deps",
            "--wheel-dir",
            str(wheel_dir),
            str(ROOT),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    wheel = next(wheel_dir.glob("game_translator-*.whl"))
    with ZipFile(wheel) as archive:
        archive_names = set(archive.namelist())
        metadata_name = next(
            name for name in archive_names if name.endswith(".dist-info/METADATA")
        )
        metadata = Parser().parsestr(archive.read(metadata_name).decode("utf-8"))
        packaged_migrations = tuple(
            sorted(
                Path(name).name
                for name in archive_names
                if "/infrastructure/persistence/migrations/versions/" in name
                and Path(name).name[:4].isdigit()
                and name.endswith(".py")
            )
        )
        assert packaged_migrations == EXPECTED_MIGRATIONS
        assert any(
            name.endswith("/infrastructure/ai/templates/rosetta_chat.jinja")
            for name in archive_names
        )
    declared_dependencies = tuple(
        requirement.casefold() for requirement in metadata.get_all("Requires-Dist", [])
    )
    for dependency in (
        "alembic",
        "httpx",
        "jsonschema",
        "opencv-contrib-python",
        "paddleocr",
        "paddlepaddle",
        "pillow",
        "psutil",
        "pydantic",
        "pydantic-settings",
        "pyside6",
        "pywin32",
        "rfc3339-validator",
        "sqlalchemy",
    ):
        assert any(
            requirement.startswith(dependency) for requirement in declared_dependencies
        ), dependency
    install_root = tmp_path / "installed"
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-compile",
            "--no-deps",
            "--target",
            str(install_root),
            str(wheel),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    application_root = tmp_path / "application-data"
    smoke_script = """
import sys
from importlib import resources
from pathlib import Path
from sqlalchemy import text

install_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(install_root))
import game_translator
from game_translator.bootstrap.application import build_runtime
from game_translator.infrastructure.config import AppPaths

assert Path(game_translator.__file__).resolve().is_relative_to(install_root)
migrations = resources.files("game_translator.infrastructure.persistence.migrations")
assert migrations.joinpath("env.py").is_file()
assert migrations.joinpath("script.py.mako").is_file()
assert migrations.joinpath("versions", "0001_foundation.py").is_file()
assert migrations.joinpath(
    "versions", "0013_phase12c_overlay_edit_hotkey.py"
).is_file()
template = resources.files("game_translator.infrastructure.ai.templates").joinpath(
    "rosetta_chat.jinja"
)
assert template.is_file()
assert "system" in template.read_text(encoding="utf-8")
runtime = build_runtime(AppPaths.from_root(Path(sys.argv[2])))
try:
    with runtime.engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert version == "0013_phase12c_overlay_edit_hotkey"
finally:
    runtime.close()
"""
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["QT_API"] = "pyside6"
    environment["QT_QPA_PLATFORM"] = "offscreen"
    subprocess.run(
        [sys.executable, "-I", "-c", smoke_script, str(install_root), str(application_root)],
        cwd=tmp_path,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
