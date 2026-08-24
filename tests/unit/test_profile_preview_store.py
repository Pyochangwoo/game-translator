import os
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from PIL import Image

from game_translator.domain.models import CapturedFrame
from game_translator.infrastructure.persistence import FileProfilePreviewStore
from game_translator.infrastructure.persistence import profile_preview_store as store_module

_REVISION = datetime(2026, 8, 24, 12, 0, tzinfo=UTC)


def _frame(first_bgra: bytes, second_bgra: bytes) -> CapturedFrame:
    return CapturedFrame(
        width=2,
        height=1,
        stride=8,
        data=first_bgra + second_bgra,
        capture_ms=1.0,
    )


def _pixels(path) -> list[tuple[int, int, int]]:
    with Image.open(path) as image:
        assert image.format == "PNG"
        assert image.mode == "RGB"
        return [image.getpixel((x, 0)) for x in range(2)]


def _solid_frame(width: int, height: int) -> CapturedFrame:
    pixel = b"\x20\x40\x80\xff"
    return CapturedFrame(
        width=width,
        height=height,
        stride=width * 4,
        data=pixel * width * height,
        capture_ms=1.0,
    )


def test_profile_preview_store_saves_replaces_locates_and_deletes_png(tmp_path) -> None:
    profile_id = str(uuid4())
    store = FileProfilePreviewStore(tmp_path / "profile-previews")

    path = store.save(
        profile_id,
        _REVISION,
        _frame(b"\x00\x00\xff\xff", b"\x00\xff\x00\xff"),
    )

    assert path == tmp_path / "profile-previews" / f"{profile_id}.png"
    assert store.locate(profile_id, _REVISION) == path
    assert _pixels(path) == [(255, 0, 0), (0, 255, 0)]

    replaced = store.save(
        profile_id,
        _REVISION,
        _frame(b"\xff\x00\x00\xff", b"\xff\xff\xff\xff"),
    )

    assert replaced == path
    assert _pixels(path) == [(0, 0, 255), (255, 255, 255)]
    assert not tuple(path.parent.glob(".*.tmp"))
    assert store.delete(profile_id)
    assert store.locate(profile_id, _REVISION) is None
    assert not store.delete(profile_id)


def test_profile_preview_store_tolerates_a_missing_preview(tmp_path) -> None:
    profile_id = str(uuid4())
    root = tmp_path / "profile-previews"
    store = FileProfilePreviewStore(root)

    assert store.locate(profile_id, _REVISION) is None
    assert not store.delete(profile_id)
    assert not root.exists()


def test_cleanup_orphans_removes_only_unreferenced_canonical_direct_png(
    tmp_path,
) -> None:
    current_id = str(uuid4())
    orphan_id = str(uuid4())
    store = FileProfilePreviewStore(tmp_path / "profile-previews")
    current_path = store.save(current_id, _REVISION, _solid_frame(1, 1))
    orphan_path = store.save(orphan_id, _REVISION, _solid_frame(1, 1))
    root = store.root

    abnormal_paths = (
        root / f"{str(uuid4()).upper()}.png",
        root / f"{uuid4()}.PNG",
        root / "not-a-uuid.png",
        root / f"{uuid4()}.png.backup",
    )
    for path in abnormal_paths:
        path.write_bytes(b"preserve")
    directory = root / f"{uuid4()}.png"
    directory.mkdir()
    nested = root / "nested"
    nested.mkdir()
    nested_preview = nested / f"{uuid4()}.png"
    nested_preview.write_bytes(b"preserve")

    result = store.cleanup_orphans({current_id})

    assert result.removed_count == 1
    assert result.failed_count == 0
    assert not result.scan_failed
    assert current_path.exists()
    assert not orphan_path.exists()
    assert all(path.exists() for path in abnormal_paths)
    assert directory.is_dir()
    assert nested_preview.exists()


def test_cleanup_orphans_preserves_symlinked_files(tmp_path) -> None:
    root = tmp_path / "profile-previews"
    root.mkdir()
    external = tmp_path / "external.png"
    external.write_bytes(b"preserve")
    symlink = root / f"{uuid4()}.png"
    symlink.symlink_to(external)

    result = FileProfilePreviewStore(root).cleanup_orphans(())

    assert result.removed_count == 0
    assert result.failed_count == 0
    assert external.read_bytes() == b"preserve"
    assert symlink.is_symlink()


def test_cleanup_orphans_continues_after_delete_failure(tmp_path, monkeypatch) -> None:
    store = FileProfilePreviewStore(tmp_path / "profile-previews")
    failed_path = store.save(str(uuid4()), _REVISION, _solid_frame(1, 1))
    removed_path = store.save(str(uuid4()), _REVISION, _solid_frame(1, 1))
    original_unlink = store_module.os.unlink

    def fail_one_unlink(path: os.PathLike[str] | str) -> None:
        if os.fspath(path) == os.fspath(failed_path):
            raise PermissionError("preview is busy")
        original_unlink(path)

    monkeypatch.setattr(store_module.os, "unlink", fail_one_unlink)

    result = store.cleanup_orphans(())

    assert result.removed_count == 1
    assert result.failed_count == 1
    assert not result.scan_failed
    assert failed_path.exists()
    assert not removed_path.exists()


def test_cleanup_orphans_validates_all_retained_ids_before_deleting(tmp_path) -> None:
    store = FileProfilePreviewStore(tmp_path / "profile-previews")
    orphan_path = store.save(str(uuid4()), _REVISION, _solid_frame(1, 1))

    with pytest.raises(ValueError, match="profile_id"):
        store.cleanup_orphans((str(uuid4()), "not-a-profile-id"))

    assert orphan_path.exists()


def test_cleanup_orphans_tolerates_missing_or_unreadable_root(tmp_path) -> None:
    missing_store = FileProfilePreviewStore(tmp_path / "missing")

    missing_result = missing_store.cleanup_orphans(())

    assert missing_result.removed_count == 0
    assert missing_result.failed_count == 0
    assert not missing_result.scan_failed

    file_root = tmp_path / "not-a-directory"
    file_root.write_bytes(b"not a directory")
    unreadable_result = FileProfilePreviewStore(file_root).cleanup_orphans(())

    assert unreadable_result.removed_count == 0
    assert unreadable_result.failed_count == 0
    assert unreadable_result.scan_failed


def test_profile_preview_store_bounds_saved_thumbnail(tmp_path, monkeypatch) -> None:
    profile_id = str(uuid4())
    store = FileProfilePreviewStore(tmp_path / "profile-previews")
    monkeypatch.setattr(store_module, "_MAX_PREVIEW_SIZE", (4, 3))

    path = store.save(profile_id, _REVISION, _solid_frame(8, 4))

    with Image.open(path) as preview:
        assert preview.size == (4, 2)
    assert store.locate(profile_id, _REVISION) == path


def test_profile_preview_store_ignores_corrupt_or_oversized_png(
    tmp_path,
    monkeypatch,
) -> None:
    profile_id = str(uuid4())
    store = FileProfilePreviewStore(tmp_path / "profile-previews")
    root = tmp_path / "profile-previews"
    root.mkdir()
    path = root / f"{profile_id}.png"
    path.write_bytes(b"not-a-png")

    assert store.locate(profile_id, _REVISION) is None

    Image.new("RGB", (4, 4), "red").save(path, format="PNG")
    monkeypatch.setattr(store_module, "_MAX_PREVIEW_SIZE", (2, 2))

    assert store.locate(profile_id, _REVISION) is None


def test_profile_preview_store_preserves_previous_png_when_replace_fails(
    tmp_path,
    monkeypatch,
) -> None:
    profile_id = str(uuid4())
    store = FileProfilePreviewStore(tmp_path / "profile-previews")
    path = store.save(
        profile_id,
        _REVISION,
        _frame(b"\x00\x00\xff\xff", b"\x00\xff\x00\xff"),
    )

    def fail_replace(_source: os.PathLike[str], _destination: os.PathLike[str]) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(store_module.os, "replace", fail_replace)

    with pytest.raises(OSError, match="replace failed"):
        store.save(
            profile_id,
            _REVISION + timedelta(seconds=1),
            _frame(b"\xff\x00\x00\xff", b"\xff\xff\xff\xff"),
        )

    assert _pixels(path) == [(255, 0, 0), (0, 255, 0)]
    assert store.locate(profile_id, _REVISION) == path
    assert store.locate(profile_id, _REVISION + timedelta(seconds=1)) is None
    assert not tuple(path.parent.glob(".*.tmp"))


@pytest.mark.parametrize(
    "profile_id",
    [
        "",
        "../preview",
        str(uuid4()).upper(),
        str(UUID(int=0)),
        f"{uuid4()}.png",
    ],
)
def test_profile_preview_store_rejects_unsafe_profile_ids(tmp_path, profile_id) -> None:
    store = FileProfilePreviewStore(tmp_path / "profile-previews")

    with pytest.raises(ValueError, match="profile_id"):
        store.locate(profile_id, _REVISION)


def test_profile_preview_store_rejects_non_text_profile_id(tmp_path) -> None:
    store = FileProfilePreviewStore(tmp_path / "profile-previews")

    with pytest.raises(TypeError, match="profile_id"):
        store.delete(1)  # type: ignore[arg-type]


def test_profile_preview_store_rejects_invalid_revision(tmp_path) -> None:
    profile_id = str(uuid4())
    store = FileProfilePreviewStore(tmp_path / "profile-previews")

    with pytest.raises(TypeError, match="profile_updated_at"):
        store.locate(profile_id, "2026-08-24")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="timezone-aware"):
        store.save(profile_id, datetime(2026, 8, 24), _solid_frame(1, 1))
