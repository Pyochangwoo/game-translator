from __future__ import annotations

import hashlib
import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from game_translator.infrastructure.packaging import manifest as manifest_module
from game_translator.infrastructure.packaging.manifest import (
    ReleaseManifestError,
    load_release_manifest,
    verify_release_tree,
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_record(path: str, data: bytes, *, role: str = "RUNTIME") -> dict[str, object]:
    return {
        "path": path,
        "size_bytes": len(data),
        "sha256": _sha256(data),
        "role": role,
    }


def _component(
    component_id: str,
    files: list[dict[str, object]],
    *,
    required: bool = True,
    redistribution_approved: bool = True,
    license_reference: str = "Apache-2.0",
) -> dict[str, object]:
    return {
        "component_id": component_id,
        "role": "APPLICATION" if component_id == "app" else "OPTIONAL_MODEL",
        "required": required,
        "version": "test-1",
        "license_reference": license_reference,
        "redistribution_approved": redistribution_approved,
        "files": files,
    }


def _manifest(components: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "product_version": "0.1.0-test",
        "source_commit": "contract-only-working-tree",
        "target_architecture": "windows-x86_64",
        "sku": "BASE",
        "build_tools": [
            {"name": "python", "version": "3.11-test"},
            {"name": "nuitka", "version": "test"},
        ],
        "network_policy": "NO_INSTALL_DOWNLOADS",
        "data_preservation_policy": "PRESERVE_USER_DATA_BY_DEFAULT",
        "release_eligible": False,
        "components": components,
    }


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_asset(root: Path, relative_path: str, data: bytes) -> None:
    destination = root.joinpath(*relative_path.split("/"))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)


def _valid_tree(tmp_path: Path) -> tuple[Path, dict[str, object]]:
    root = tmp_path / "release"
    app_data = b"tiny fake executable"
    template_data = b"{{ fake_template }}\n"
    _write_asset(root, "GameTranslator.exe", app_data)
    _write_asset(root, "resources/templates/rosetta_chat.jinja", template_data)
    payload = _manifest(
        [
            _component(
                "app",
                [
                    _file_record("GameTranslator.exe", app_data, role="EXECUTABLE"),
                    _file_record(
                        "resources/templates/rosetta_chat.jinja",
                        template_data,
                        role="TEMPLATE",
                    ),
                ],
            )
        ]
    )
    _write_json(root / "release-manifest.json", payload)
    return root, payload


def test_valid_tiny_tree_returns_immutable_contract_only_dtos(tmp_path: Path) -> None:
    root, _ = _valid_tree(tmp_path)

    result = verify_release_tree(root)

    assert result.present_component_ids == ("app",)
    assert result.verified_file_count == 2
    assert result.manifest.release_eligible is False
    assert result.manifest.components[0].files[0].path == "GameTranslator.exe"
    assert isinstance(result.manifest.components, tuple)
    assert isinstance(result.manifest.components[0].files, tuple)
    with pytest.raises(FrozenInstanceError):
        result.manifest.sku = "FULL_LOCAL"  # type: ignore[misc]


@pytest.mark.parametrize(
    "invalid_path",
    [
        "",
        "/absolute.bin",
        "//server/share/file.bin",
        "C:/drive.bin",
        "file.bin:stream",
        "dir\\file.bin",
        ".",
        "../escape.bin",
        "dir/../escape.bin",
        "dir//file.bin",
        "dir/",
        "CON",
        "aux.txt",
        "dir/LPT9.log",
        "runtime/COM¹.dll",
        "CONOUT$",
        "trailing.",
        "trailing ",
        "bad?.bin",
    ],
)
def test_unsafe_windows_release_paths_are_rejected(
    tmp_path: Path,
    invalid_path: str,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    payload = _manifest([_component("app", [_file_record(invalid_path, b"x")])])
    _write_json(manifest_path, payload)

    with pytest.raises(ReleaseManifestError):
        load_release_manifest(manifest_path)


def test_unicode_case_insensitive_file_collision_is_rejected(tmp_path: Path) -> None:
    payload = _manifest(
        [
            _component(
                "app",
                [
                    _file_record("runtime/Straße.dll", b"one"),
                    _file_record("runtime/STRASSE.dll", b"two"),
                ],
            )
        ]
    )
    manifest_path = tmp_path / "manifest.json"
    _write_json(manifest_path, payload)

    with pytest.raises(ReleaseManifestError, match="collide case-insensitively"):
        load_release_manifest(manifest_path)


@pytest.mark.parametrize(
    ("raw_json", "message"),
    [
        ('{"schema_version":1,"schema_version":1}', "duplicate object key"),
        ('{"schema_version":NaN}', "non-standard JSON number"),
        ('{"schema_version":Infinity}', "non-standard JSON number"),
    ],
)
def test_non_strict_json_constructs_are_rejected(
    tmp_path: Path,
    raw_json: str,
    message: str,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(raw_json, encoding="utf-8")

    with pytest.raises(ReleaseManifestError, match=message):
        load_release_manifest(manifest_path)


def test_invalid_utf8_and_unknown_fields_are_rejected(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_bytes(b'{"schema_version":"\xff"}')
    with pytest.raises(ReleaseManifestError, match="strict UTF-8"):
        load_release_manifest(manifest_path)

    manifest_path.write_bytes(b"\xef\xbb\xbf{}")
    with pytest.raises(ReleaseManifestError, match="invalid manifest JSON"):
        load_release_manifest(manifest_path)

    payload = _manifest([_component("app", [_file_record("app.exe", b"x")])])
    payload["unexpected"] = True
    _write_json(manifest_path, payload)
    with pytest.raises(ReleaseManifestError, match="unknown fields: unexpected"):
        load_release_manifest(manifest_path)

    del payload["unexpected"]
    component = payload["components"][0]  # type: ignore[index]
    component["files"][0]["unexpected"] = True  # type: ignore[index]
    _write_json(manifest_path, payload)
    with pytest.raises(ReleaseManifestError, match="unknown fields: unexpected"):
        load_release_manifest(manifest_path)


def test_escaped_unpaired_unicode_surrogate_is_rejected(tmp_path: Path) -> None:
    payload = _manifest([_component("app", [_file_record("app.exe", b"x")])])
    raw = json.dumps(payload).replace("app.exe", r"bad\ud800.exe")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(raw, encoding="utf-8")

    with pytest.raises(ReleaseManifestError, match="invalid Unicode surrogate"):
        load_release_manifest(manifest_path)


def test_file_size_and_sha256_tampering_are_rejected(tmp_path: Path) -> None:
    root, _ = _valid_tree(tmp_path)
    executable = root / "GameTranslator.exe"
    executable.write_bytes(b"tiny fake executablE")

    with pytest.raises(ReleaseManifestError, match="SHA-256 mismatch"):
        verify_release_tree(root)

    executable.write_bytes(b"longer tampered executable")
    with pytest.raises(ReleaseManifestError) as caught:
        verify_release_tree(root)
    assert "size mismatch" in str(caught.value)
    assert "SHA-256 mismatch" in str(caught.value)


def test_required_component_missing_and_unlisted_files_fail_closed(tmp_path: Path) -> None:
    root, payload = _valid_tree(tmp_path)
    (root / "GameTranslator.exe").unlink()

    with pytest.raises(ReleaseManifestError, match="partially present: app"):
        verify_release_tree(root)

    _write_asset(root, "GameTranslator.exe", b"tiny fake executable")
    _write_asset(root, "unlisted-debug.log", b"not allowed")
    with pytest.raises(
        ReleaseManifestError,
        match=r"unlisted release file: unlisted-debug\.log",
    ):
        verify_release_tree(root)

    for record in payload["components"][0]["files"]:  # type: ignore[index]
        path = root.joinpath(*record["path"].split("/"))  # type: ignore[union-attr]
        path.unlink()
    with pytest.raises(ReleaseManifestError, match="required component is missing: app"):
        verify_release_tree(root)


def test_optional_component_is_atomic_when_absent_complete_or_partial(tmp_path: Path) -> None:
    root, payload = _valid_tree(tmp_path)
    model_files = [
        _file_record("models/optional/config.json", b"{}"),
        _file_record("models/optional/model.gguf", b"tiny fake weight"),
    ]
    payload["components"].append(  # type: ignore[union-attr]
        _component("optional-model", model_files, required=False)
    )
    _write_json(root / "release-manifest.json", payload)

    absent = verify_release_tree(root)
    assert absent.present_component_ids == ("app",)

    _write_asset(root, "models/optional/config.json", b"{}")
    with pytest.raises(ReleaseManifestError, match="only partially present: optional-model"):
        verify_release_tree(root)

    _write_asset(root, "models/optional/model.gguf", b"tiny fake weight")
    complete = verify_release_tree(root)
    assert complete.present_component_ids == ("app", "optional-model")
    assert complete.verified_file_count == 4


def test_bundled_unapproved_or_noassertion_component_is_rejected(tmp_path: Path) -> None:
    root, payload = _valid_tree(tmp_path)
    model_data = b"tiny fake weight"
    model = _component(
        "model",
        [_file_record("models/model.gguf", model_data)],
        required=False,
        redistribution_approved=False,
    )
    payload["components"].append(model)  # type: ignore[union-attr]
    _write_json(root / "release-manifest.json", payload)

    assert verify_release_tree(root).present_component_ids == ("app",)

    _write_asset(root, "models/model.gguf", model_data)
    with pytest.raises(ReleaseManifestError, match="not approved for redistribution"):
        verify_release_tree(root)

    model["redistribution_approved"] = True
    model["license_reference"] = "NOASSERTION"
    _write_json(root / "release-manifest.json", payload)
    with pytest.raises(ReleaseManifestError, match="NOASSERTION license"):
        verify_release_tree(root)


def test_manifest_path_escape_and_reparse_entries_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _ = _valid_tree(tmp_path)
    with pytest.raises(ReleaseManifestError, match="traversal segment"):
        verify_release_tree(root, manifest_relative_path="../release-manifest.json")

    original = manifest_module._is_symlink_or_reparse

    def fake_reparse(path: Path) -> bool:
        return path.name == "GameTranslator.exe" or original(path)

    monkeypatch.setattr(manifest_module, "_is_symlink_or_reparse", fake_reparse)
    with pytest.raises(ReleaseManifestError, match="symlink or reparse file"):
        verify_release_tree(root)


def test_release_root_reparse_ancestor_is_rejected_before_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _ = _valid_tree(tmp_path)
    reparse_ancestor = root.parent
    original = manifest_module._is_symlink_or_reparse

    def fake_reparse(path: Path) -> bool:
        return path == reparse_ancestor or original(path)

    monkeypatch.setattr(manifest_module, "_is_symlink_or_reparse", fake_reparse)
    with pytest.raises(
        ReleaseManifestError,
        match="release root contains a symlink or reparse path component",
    ):
        verify_release_tree(root)


def test_release_root_reparse_is_rejected_before_dereferencing_directory_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, _ = _valid_tree(tmp_path)
    original = manifest_module._is_symlink_or_reparse

    def fake_reparse(path: Path) -> bool:
        return path == root or original(path)

    def fail_if_dereferenced(_path: Path) -> bool:
        raise AssertionError("release root was dereferenced before its lexical reparse check")

    monkeypatch.setattr(manifest_module, "_is_symlink_or_reparse", fake_reparse)
    monkeypatch.setattr(Path, "exists", fail_if_dereferenced)
    monkeypatch.setattr(Path, "is_dir", fail_if_dereferenced)

    with pytest.raises(
        ReleaseManifestError,
        match="release root contains a symlink or reparse path component",
    ):
        verify_release_tree(root)


def test_broken_release_root_symlink_is_reported_as_reparse(tmp_path: Path) -> None:
    broken_root = tmp_path / "broken-release-root"
    try:
        broken_root.symlink_to(tmp_path / "missing-target", target_is_directory=True)
    except OSError as error:
        pytest.skip(f"directory symlink is unavailable: {error}")

    with pytest.raises(
        ReleaseManifestError,
        match="release root contains a symlink or reparse path component",
    ):
        verify_release_tree(broken_root)


def test_manifest_self_reference_and_declared_directory_are_rejected(tmp_path: Path) -> None:
    root, payload = _valid_tree(tmp_path)
    payload["components"].append(  # type: ignore[union-attr]
        _component(
            "self-reference",
            [_file_record("RELEASE-MANIFEST.JSON", b"impossible")],
            required=False,
        )
    )
    _write_json(root / "release-manifest.json", payload)
    with pytest.raises(ReleaseManifestError, match="cannot declare itself"):
        verify_release_tree(root)

    payload["components"].pop()  # type: ignore[union-attr]
    payload["components"].append(  # type: ignore[union-attr]
        _component(
            "directory-instead-of-file",
            [_file_record("models/model.gguf", b"weight")],
            required=False,
        )
    )
    (root / "models" / "model.gguf").mkdir(parents=True)
    _write_json(root / "release-manifest.json", payload)
    with pytest.raises(ReleaseManifestError, match="not a regular file"):
        verify_release_tree(root)
