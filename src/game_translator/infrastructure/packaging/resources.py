from __future__ import annotations

import os
import stat
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType

from game_translator.domain.ocr import OcrModelVariant


class InstallRootOrigin(StrEnum):
    """How the immutable installation root was selected."""

    EXPLICIT = "EXPLICIT"
    FROZEN_EXECUTABLE = "FROZEN_EXECUTABLE"
    PACKAGED_EXECUTABLE = "PACKAGED_EXECUTABLE"
    DEVELOPMENT_TREE = "DEVELOPMENT_TREE"


PADDLE_MODEL_DIRECTORY_NAMES: Mapping[OcrModelVariant, tuple[str, str]] = (
    MappingProxyType(
        {
            OcrModelVariant.SMALL: (
                "PP-OCRv6_small_det",
                "PP-OCRv6_small_rec",
            ),
            OcrModelVariant.TINY: (
                "PP-OCRv6_tiny_det",
                "PP-OCRv6_tiny_rec",
            ),
        }
    )
)
PADDLE_MODEL_RUNTIME_FILE_NAMES = (
    "inference.json",
    "inference.pdiparams",
    "inference.yml",
)


def paddle_model_directory_names(model: OcrModelVariant) -> tuple[str, str]:
    if not isinstance(model, OcrModelVariant):
        raise TypeError("model must be OcrModelVariant.")
    return PADDLE_MODEL_DIRECTORY_NAMES[model]


@dataclass(frozen=True, slots=True)
class PaddleModelDirectories:
    """Absolute local directories for one detection/recognition model pair."""

    model: OcrModelVariant
    detection: Path
    recognition: Path

    def __post_init__(self) -> None:
        if not isinstance(self.model, OcrModelVariant):
            raise TypeError("model must be OcrModelVariant.")
        for field_name, path in (
            ("detection", self.detection),
            ("recognition", self.recognition),
        ):
            if not isinstance(path, Path):
                raise TypeError(f"{field_name} must be Path.")
            if not path.is_absolute():
                raise ValueError(f"{field_name} must be an absolute path.")

    @property
    def complete(self) -> bool:
        return not self.missing_directory_names()

    @property
    def required_runtime_files(self) -> tuple[Path, ...]:
        return tuple(
            directory / file_name
            for directory in (self.detection, self.recognition)
            for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES
        )

    def missing_directory_names(self) -> tuple[str, ...]:
        """Return missing/unsafe model resources while retaining the legacy API name."""

        missing: list[str] = []
        for directory in (self.detection, self.recognition):
            if not _is_plain_directory(directory):
                missing.append(directory.name)
                continue
            missing.extend(
                f"{directory.name}/{file_name}"
                for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES
                if not _is_plain_nonempty_file(directory / file_name)
            )
        return tuple(missing)


@dataclass(frozen=True, slots=True)
class InstallResourceLocator:
    """Resolve read-only installation assets independently from user AppPaths."""

    install_root: Path
    packaged: bool
    frozen: bool
    origin: InstallRootOrigin

    def __post_init__(self) -> None:
        if not isinstance(self.install_root, Path):
            raise TypeError("install_root must be Path.")
        if not self.install_root.is_absolute():
            raise ValueError("install_root must be an absolute path.")
        if not isinstance(self.packaged, bool):
            raise TypeError("packaged must be a boolean.")
        if not isinstance(self.frozen, bool):
            raise TypeError("frozen must be a boolean.")
        if self.frozen and not self.packaged:
            raise ValueError("A frozen runtime must use packaged resource policy.")
        if not isinstance(self.origin, InstallRootOrigin):
            raise TypeError("origin must be InstallRootOrigin.")

    @classmethod
    def discover(
        cls,
        *,
        install_root: Path | None = None,
        packaged: bool | None = None,
        frozen: bool | None = None,
        executable_path: Path | None = None,
        module_path: Path | None = None,
    ) -> InstallResourceLocator:
        """Discover the root, with an explicit root taking precedence in every mode."""

        _optional_path(install_root, "install_root")
        _optional_path(executable_path, "executable_path")
        _optional_path(module_path, "module_path")
        _optional_bool(packaged, "packaged")
        _optional_bool(frozen, "frozen")

        runtime_frozen = _is_frozen_runtime() if frozen is None else frozen
        runtime_packaged = runtime_frozen if packaged is None else packaged
        if runtime_frozen and not runtime_packaged:
            raise ValueError("A frozen runtime cannot disable packaged resource policy.")

        if install_root is not None:
            root = _lexical_absolute(install_root)
            origin = InstallRootOrigin.EXPLICIT
        elif runtime_frozen or runtime_packaged:
            executable = executable_path or Path(sys.executable)
            root = _lexical_absolute(executable).parent
            origin = (
                InstallRootOrigin.FROZEN_EXECUTABLE
                if runtime_frozen
                else InstallRootOrigin.PACKAGED_EXECUTABLE
            )
        else:
            module = (module_path or Path(__file__)).expanduser().resolve()
            root = _development_root(module)
            origin = InstallRootOrigin.DEVELOPMENT_TREE

        return cls(
            install_root=root,
            packaged=runtime_packaged,
            frozen=runtime_frozen,
            origin=origin,
        )

    @property
    def resources_root(self) -> Path:
        return self.install_root / "resources"

    @property
    def migrations_root(self) -> Path:
        return self.resources_root / "migrations"

    @property
    def rosetta_template(self) -> Path:
        return self.resources_root / "templates" / "rosetta_chat.jinja"

    @property
    def release_manifest(self) -> Path:
        return self.install_root / "release-manifest.json"

    @property
    def llama_runtime_root(self) -> Path:
        return self.install_root / "runtime" / "llama"

    @property
    def llama_server_executable(self) -> Path:
        return self.llama_runtime_root / "llama-server.exe"

    @property
    def rosetta_model(self) -> Path:
        return self.install_root / "models" / "llm" / "rosetta.gguf"

    @property
    def ocr_models_root(self) -> Path:
        return self.install_root / "models" / "ocr"

    def paddle_model_directories(
        self,
        model: OcrModelVariant,
    ) -> PaddleModelDirectories:
        detection_name, recognition_name = paddle_model_directory_names(model)
        return PaddleModelDirectories(
            model=model,
            detection=self.ocr_models_root / detection_name,
            recognition=self.ocr_models_root / recognition_name,
        )

    def missing_paddle_model_directories(self) -> tuple[str, ...]:
        missing: list[str] = []
        for model in OcrModelVariant:
            missing.extend(self.paddle_model_directories(model).missing_directory_names())
        return tuple(missing)

    def required_paddle_model_files(self) -> tuple[Path, ...]:
        return tuple(
            path
            for model in OcrModelVariant
            for path in self.paddle_model_directories(model).required_runtime_files
        )


def _optional_path(value: Path | None, field_name: str) -> None:
    if value is not None and not isinstance(value, Path):
        raise TypeError(f"{field_name} must be Path or None.")


def _optional_bool(value: bool | None, field_name: str) -> None:
    if value is not None and not isinstance(value, bool):
        raise TypeError(f"{field_name} must be a boolean or None.")


def _is_frozen_runtime() -> bool:
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def _lexical_absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.fspath(path.expanduser())))


def _has_reparse_attribute(status: os.stat_result) -> bool:
    return bool(getattr(status, "st_file_attributes", 0) & 0x0400)


def _is_plain_directory(path: Path) -> bool:
    try:
        status = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(status.st_mode) and not _has_reparse_attribute(status)


def _is_plain_nonempty_file(path: Path) -> bool:
    try:
        status = path.lstat()
    except OSError:
        return False
    return (
        stat.S_ISREG(status.st_mode)
        and not _has_reparse_attribute(status)
        and status.st_size > 0
    )


def _development_root(module_path: Path) -> Path:
    for candidate in module_path.parents:
        if (candidate / "pyproject.toml").is_file():
            return candidate
    # Installed development wheels do not have a repository marker. In that
    # case use the package container without consulting AppPaths or cwd.
    parents = module_path.parents
    return parents[3] if len(parents) > 3 else module_path.parent


__all__ = [
    "PADDLE_MODEL_DIRECTORY_NAMES",
    "PADDLE_MODEL_RUNTIME_FILE_NAMES",
    "InstallResourceLocator",
    "InstallRootOrigin",
    "PaddleModelDirectories",
    "paddle_model_directory_names",
]
