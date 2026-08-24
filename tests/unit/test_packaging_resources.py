from __future__ import annotations

import os
from pathlib import Path

import pytest

from game_translator.domain.ocr import OcrModelVariant
from game_translator.infrastructure.packaging.resources import (
    PADDLE_MODEL_DIRECTORY_NAMES,
    PADDLE_MODEL_RUNTIME_FILE_NAMES,
    InstallResourceLocator,
    InstallRootOrigin,
)


def _write_runtime_files(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES:
        (directory / file_name).write_bytes(b"runtime")


def test_explicit_install_root_wins_in_frozen_packaged_mode(tmp_path: Path) -> None:
    explicit_root = tmp_path / "explicit"
    executable = tmp_path / "ignored" / "GameTranslator.exe"

    locator = InstallResourceLocator.discover(
        install_root=explicit_root,
        packaged=True,
        frozen=True,
        executable_path=executable,
    )

    assert locator.install_root == explicit_root.resolve()
    assert locator.origin is InstallRootOrigin.EXPLICIT
    assert locator.packaged is True
    assert locator.frozen is True


@pytest.mark.parametrize(
    ("frozen", "origin"),
    [
        (False, InstallRootOrigin.PACKAGED_EXECUTABLE),
        (True, InstallRootOrigin.FROZEN_EXECUTABLE),
    ],
)
def test_packaged_and_frozen_roots_use_executable_parent(
    tmp_path: Path,
    frozen: bool,
    origin: InstallRootOrigin,
) -> None:
    executable = tmp_path / "install" / "GameTranslator.exe"

    locator = InstallResourceLocator.discover(
        packaged=True,
        frozen=frozen,
        executable_path=executable,
    )

    assert locator.install_root == executable.parent.resolve()
    assert locator.origin is origin


def test_packaged_and_explicit_roots_preserve_lexical_reparse_path(
    tmp_path: Path,
) -> None:
    target = tmp_path / "target"
    target.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(target, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlink is unavailable: {error}")

    expected = Path(os.path.abspath(alias))
    explicit = InstallResourceLocator.discover(
        install_root=alias,
        packaged=True,
        frozen=False,
    )
    packaged = InstallResourceLocator.discover(
        executable_path=alias / "GameTranslator.exe",
        packaged=True,
        frozen=False,
    )

    assert explicit.install_root == expected
    assert packaged.install_root == expected
    assert explicit.install_root != target.resolve()
    assert explicit.install_root.is_symlink()


def test_development_root_is_anchored_to_repository_marker_not_cwd(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    module_path = repository / "src" / "game_translator" / "module.py"
    module_path.parent.mkdir(parents=True)
    (repository / "pyproject.toml").write_text("[project]\n", encoding="utf-8")

    locator = InstallResourceLocator.discover(
        packaged=False,
        frozen=False,
        module_path=module_path,
    )

    assert locator.install_root == repository.resolve()
    assert locator.origin is InstallRootOrigin.DEVELOPMENT_TREE


def test_locator_exposes_fixed_read_only_resource_layout(tmp_path: Path) -> None:
    locator = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )

    assert locator.resources_root == tmp_path / "resources"
    assert locator.migrations_root == tmp_path / "resources" / "migrations"
    assert locator.rosetta_template == (
        tmp_path / "resources" / "templates" / "rosetta_chat.jinja"
    )
    assert locator.release_manifest == tmp_path / "release-manifest.json"
    assert locator.llama_server_executable == (
        tmp_path / "runtime" / "llama" / "llama-server.exe"
    )
    assert locator.rosetta_model == tmp_path / "models" / "llm" / "rosetta.gguf"
    assert locator.ocr_models_root == tmp_path / "models" / "ocr"


def test_locator_resolves_all_small_and_tiny_model_pairs(tmp_path: Path) -> None:
    locator = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )
    assert locator.missing_paddle_model_directories() == (
        "PP-OCRv6_small_det",
        "PP-OCRv6_small_rec",
        "PP-OCRv6_tiny_det",
        "PP-OCRv6_tiny_rec",
    )

    for model, names in PADDLE_MODEL_DIRECTORY_NAMES.items():
        directories = locator.paddle_model_directories(model)
        assert (directories.detection.name, directories.recognition.name) == names
        _write_runtime_files(directories.detection)
        _write_runtime_files(directories.recognition)
        assert directories.complete is True

    assert locator.missing_paddle_model_directories() == ()


def test_model_pair_rejects_missing_empty_and_symlinked_runtime_files(
    tmp_path: Path,
) -> None:
    locator = InstallResourceLocator.discover(
        install_root=tmp_path,
        packaged=True,
        frozen=False,
    )
    directories = locator.paddle_model_directories(OcrModelVariant.SMALL)
    _write_runtime_files(directories.detection)
    _write_runtime_files(directories.recognition)

    (directories.detection / "inference.json").unlink()
    (directories.recognition / "inference.pdiparams").write_bytes(b"")

    assert directories.complete is False
    assert directories.missing_directory_names() == (
        "PP-OCRv6_small_det/inference.json",
        "PP-OCRv6_small_rec/inference.pdiparams",
    )

    target = tmp_path / "outside-inference.json"
    target.write_bytes(b"runtime")
    link = directories.detection / "inference.json"
    try:
        link.symlink_to(target)
    except OSError as error:
        pytest.skip(f"file symlink is unavailable: {error}")

    assert directories.complete is False
    assert "PP-OCRv6_small_det/inference.json" in (
        directories.missing_directory_names()
    )


def test_frozen_runtime_cannot_disable_packaged_resource_policy(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cannot disable"):
        InstallResourceLocator.discover(
            install_root=tmp_path,
            packaged=False,
            frozen=True,
        )


def test_paddle_model_directory_mapping_is_immutable() -> None:
    with pytest.raises(TypeError):
        PADDLE_MODEL_DIRECTORY_NAMES[OcrModelVariant.SMALL] = ("other", "other")  # type: ignore[index]
