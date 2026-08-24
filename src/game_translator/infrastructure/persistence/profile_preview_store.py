from __future__ import annotations

import os
import stat
import warnings
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from game_translator.application.ports.profile_preview import ProfilePreviewStore
from game_translator.domain.models import CapturedFrame, PixelFormat

_MAX_PREVIEW_SIZE = (1280, 720)
_PROFILE_REVISION_KEY = "game_translator_profile_updated_at"
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


@dataclass(frozen=True, slots=True)
class ProfilePreviewCleanupResult:
    """Best-effort orphan cleanup outcome without exposing local paths."""

    removed_count: int = 0
    failed_count: int = 0
    scan_failed: bool = False


def _profile_id(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("profile_id must be a string UUID.")
    try:
        parsed = UUID(value)
    except (AttributeError, ValueError):
        raise ValueError("profile_id must be a canonical UUID.") from None
    if parsed.int == 0 or str(parsed) != value:
        raise ValueError("profile_id must be a non-nil canonical UUID.")
    return value


def _profile_revision(value: object) -> str:
    if not isinstance(value, datetime):
        raise TypeError("profile_updated_at must be a datetime.")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("profile_updated_at must be timezone-aware.")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


class FileProfilePreviewStore(ProfilePreviewStore):
    """Store Profile example captures as local PNG files with atomic replacement."""

    def __init__(self, root: Path) -> None:
        if not isinstance(root, Path):
            raise TypeError("root must be a Path.")
        self._root = root.expanduser().resolve()

    @property
    def root(self) -> Path:
        return self._root

    def save(
        self,
        profile_id: str,
        profile_updated_at: datetime,
        frame: CapturedFrame,
    ) -> Path:
        destination = self._path(profile_id)
        revision = _profile_revision(profile_updated_at)
        if not isinstance(frame, CapturedFrame):
            raise TypeError("frame must be CapturedFrame.")
        if frame.pixel_format is not PixelFormat.BGRA8:
            raise ValueError("Profile preview storage only supports BGRA8 frames.")

        self._root.mkdir(parents=True, exist_ok=True)
        temporary = self._root / f".{destination.stem}.{uuid4().hex}.tmp"
        try:
            with Image.frombuffer(
                "RGBA",
                (frame.width, frame.height),
                frame.data,
                "raw",
                "BGRA",
                frame.stride,
                1,
            ) as borrowed:
                preview = borrowed.convert("RGB")
            try:
                preview.thumbnail(_MAX_PREVIEW_SIZE, Image.Resampling.LANCZOS)
                metadata = PngInfo()
                metadata.add_text(_PROFILE_REVISION_KEY, revision)
                preview.save(temporary, format="PNG", pnginfo=metadata)
            finally:
                preview.close()
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    def locate(
        self,
        profile_id: str,
        profile_updated_at: datetime,
    ) -> Path | None:
        path = self._path(profile_id)
        revision = _profile_revision(profile_updated_at)
        if not path.is_file():
            return None
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(path) as preview:
                    width, height = preview.size
                    if (
                        preview.format != "PNG"
                        or width < 1
                        or height < 1
                        or width > _MAX_PREVIEW_SIZE[0]
                        or height > _MAX_PREVIEW_SIZE[1]
                        or preview.info.get(_PROFILE_REVISION_KEY) != revision
                    ):
                        return None
                    preview.verify()
        except (OSError, ValueError, Image.DecompressionBombWarning):
            return None
        return path

    def delete(self, profile_id: str) -> bool:
        path = self._path(profile_id)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    def cleanup_orphans(
        self,
        current_profile_ids: Iterable[str],
    ) -> ProfilePreviewCleanupResult:
        """Remove unreferenced canonical preview files without following links."""
        if isinstance(current_profile_ids, (str, bytes)):
            raise TypeError("current_profile_ids must be an iterable of UUID strings.")
        try:
            retained_ids = frozenset(_profile_id(value) for value in current_profile_ids)
        except TypeError as error:
            if str(error).startswith("profile_id"):
                raise
            raise TypeError(
                "current_profile_ids must be an iterable of UUID strings."
            ) from error

        removed_count = 0
        failed_count = 0
        scan_failed = False
        try:
            with os.scandir(self._root) as entries:
                for entry in entries:
                    profile_id = _profile_id_from_preview_name(entry.name)
                    if profile_id is None or profile_id in retained_ids:
                        continue
                    try:
                        file_stat = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        failed_count += 1
                        continue
                    if (
                        not stat.S_ISREG(file_stat.st_mode)
                        or getattr(file_stat, "st_file_attributes", 0)
                        & _FILE_ATTRIBUTE_REPARSE_POINT
                        or getattr(file_stat, "st_nlink", 1) > 1
                    ):
                        continue
                    try:
                        os.unlink(entry.path)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        failed_count += 1
                    else:
                        removed_count += 1
        except FileNotFoundError:
            pass
        except OSError:
            scan_failed = True

        return ProfilePreviewCleanupResult(
            removed_count=removed_count,
            failed_count=failed_count,
            scan_failed=scan_failed,
        )

    def _path(self, profile_id: str) -> Path:
        return self._root / f"{_profile_id(profile_id)}.png"


def _profile_id_from_preview_name(name: str) -> str | None:
    if not name.endswith(".png"):
        return None
    try:
        return _profile_id(name.removesuffix(".png"))
    except (TypeError, ValueError):
        return None


__all__ = ["FileProfilePreviewStore", "ProfilePreviewCleanupResult"]
