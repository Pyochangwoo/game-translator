from __future__ import annotations

import json
from pathlib import Path

import pytest

from game_translator.infrastructure.packaging import generation as generation_module
from game_translator.infrastructure.packaging import manifest as manifest_module
from game_translator.infrastructure.packaging.cli import main as packaging_cli_main
from game_translator.infrastructure.packaging.generation import (
    generate_release_manifest,
    load_release_generation_metadata,
)
from game_translator.infrastructure.packaging.manifest import (
    ReleaseManifestError,
    load_release_manifest,
    verify_release_tree,
)


def _component(
    component_id: str,
    include_paths: list[tuple[str, str]],
) -> dict[str, object]:
    return {
        "component_id": component_id,
        "role": "APPLICATION",
        "required": True,
        "version": "test-1",
        "license_reference": "MIT",
        "redistribution_approved": True,
        "include_paths": [
            {"path": path, "role": role} for path, role in include_paths
        ],
    }


def _metadata(components: list[dict[str, object]]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "product_version": "0.1.0-test",
        "source_commit": "contract-only-test-commit",
        "target_architecture": "windows-x86_64",
        "sku": "BASE",
        "build_tools": [
            {"name": "Nuitka", "version": "test-4"},
            {"name": "Python", "version": "3.11-test"},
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


def _valid_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "staging"
    _write_asset(root, "GameTranslator.exe", b"fake executable")
    _write_asset(root, "_internal/z.dll", b"z")
    _write_asset(root, "_internal/a.dll", b"a")
    metadata_path = tmp_path / "metadata.json"
    _write_json(
        metadata_path,
        _metadata(
            [
                _component("runtime", [("_internal", "RUNTIME")]),
                _component("app", [("GameTranslator.exe", "EXECUTABLE")]),
            ]
        ),
    )
    return root, metadata_path, root / "release-manifest.json"


def test_generation_recursively_expands_directories_and_writes_canonical_json(
    tmp_path: Path,
) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)

    result = generate_release_manifest(
        root,
        metadata_path=metadata_path,
        output_path=output_path,
    )

    assert result.present_component_ids == ("app", "runtime")
    assert result.verified_file_count == 3
    manifest = load_release_manifest(output_path)
    assert [component.component_id for component in manifest.components] == ["app", "runtime"]
    assert [file.path for file in manifest.components[1].files] == [
        "_internal/a.dll",
        "_internal/z.dll",
    ]
    assert {file.role for file in manifest.components[1].files} == {"RUNTIME"}
    raw = output_path.read_bytes()
    assert raw.endswith(b"\n")
    assert raw == (
        json.dumps(
            json.loads(raw),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")
    assert verify_release_tree(root).verified_file_count == 3


def test_metadata_rejects_unknown_fields_duplicates_and_placeholders(
    tmp_path: Path,
) -> None:
    metadata_path = tmp_path / "metadata.json"
    payload = _metadata([_component("app", [("app.exe", "EXECUTABLE")])])
    payload["unknown"] = True
    _write_json(metadata_path, payload)
    with pytest.raises(ReleaseManifestError, match="unknown fields: unknown"):
        load_release_generation_metadata(metadata_path)

    del payload["unknown"]
    payload["build_tools"].append(  # type: ignore[union-attr]
        {"name": "python", "version": "duplicate"}
    )
    _write_json(metadata_path, payload)
    with pytest.raises(ReleaseManifestError, match="duplicate names"):
        load_release_generation_metadata(metadata_path)

    payload["build_tools"].pop()  # type: ignore[union-attr]
    payload["source_commit"] = "UNSET"
    _write_json(metadata_path, payload)
    with pytest.raises(ReleaseManifestError, match="unresolved placeholder"):
        load_release_generation_metadata(metadata_path)


def test_checked_in_style_empty_components_fail_closed(tmp_path: Path) -> None:
    metadata_path = tmp_path / "metadata.json"
    payload = _metadata([])
    payload["source_commit"] = "UNSET"
    _write_json(metadata_path, payload)

    with pytest.raises(ReleaseManifestError, match="components must be a non-empty array"):
        load_release_generation_metadata(metadata_path)


@pytest.mark.parametrize(
    "selector",
    ["../escape.dll", "/absolute.dll", "C:/drive.dll", "dir\\file.dll"],
)
def test_unsafe_include_path_is_rejected(tmp_path: Path, selector: str) -> None:
    metadata_path = tmp_path / "metadata.json"
    _write_json(metadata_path, _metadata([_component("app", [(selector, "RUNTIME")])]))

    with pytest.raises(ReleaseManifestError):
        load_release_generation_metadata(metadata_path)


def test_overlapping_selectors_are_rejected_before_tree_enumeration(tmp_path: Path) -> None:
    metadata_path = tmp_path / "metadata.json"
    _write_json(
        metadata_path,
        _metadata(
            [
                _component("runtime", [("runtime", "RUNTIME")]),
                _component("nested", [("runtime/bin/server.exe", "EXECUTABLE")]),
            ]
        ),
    )

    with pytest.raises(ReleaseManifestError, match="include paths overlap"):
        load_release_generation_metadata(metadata_path)


@pytest.mark.parametrize(
    ("selectors", "message"),
    [
        (["GameTranslator.exe", "missing.dll"], "matched no staged files"),
        (["GameTranslator.exe"], "no component metadata: _internal/a.dll"),
    ],
)
def test_unmatched_selector_and_unlisted_staged_file_fail_closed(
    tmp_path: Path,
    selectors: list[str],
    message: str,
) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)
    _write_json(
        metadata_path,
        _metadata(
            [
                _component(
                    "app",
                    [(selector, "RUNTIME") for selector in selectors],
                )
            ]
        ),
    )

    with pytest.raises(ReleaseManifestError, match=message):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=output_path,
        )
    assert not output_path.exists()


def test_reparse_staged_entry_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)
    original = manifest_module._is_symlink_or_reparse

    def fake_reparse(path: Path) -> bool:
        return path.name == "z.dll" or original(path)

    monkeypatch.setattr(manifest_module, "_is_symlink_or_reparse", fake_reparse)

    with pytest.raises(ReleaseManifestError, match="symlink or reparse file"):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=output_path,
        )
    assert not output_path.exists()


def test_reparse_release_root_ancestor_is_rejected_before_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)
    reparse_ancestor = root.parent
    original = manifest_module._is_symlink_or_reparse

    def fake_reparse(path: Path) -> bool:
        return path == reparse_ancestor or original(path)

    monkeypatch.setattr(manifest_module, "_is_symlink_or_reparse", fake_reparse)
    with pytest.raises(
        ReleaseManifestError,
        match="release root contains a symlink or reparse path component",
    ):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=output_path,
        )
    assert not output_path.exists()


def test_output_must_be_new_exact_root_manifest_without_traversal(tmp_path: Path) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)

    with pytest.raises(ReleaseManifestError, match="inside the release root"):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=tmp_path / "outside.json",
        )
    with pytest.raises(ReleaseManifestError, match="release-root file"):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=root / "nested" / "release-manifest.json",
        )
    with pytest.raises(ReleaseManifestError, match="traversal"):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=root / "nested" / ".." / "release-manifest.json",
        )

    output_path.write_text("existing", encoding="utf-8")
    with pytest.raises(ReleaseManifestError, match="refusing to overwrite"):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=output_path,
        )
    assert output_path.read_text(encoding="utf-8") == "existing"


def test_post_write_verification_failure_removes_generated_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)

    def fail_verification(*_args: object, **_kwargs: object) -> None:
        raise ReleaseManifestError("simulated staging race")

    monkeypatch.setattr(generation_module, "verify_release_tree", fail_verification)
    with pytest.raises(ReleaseManifestError, match="simulated staging race"):
        generate_release_manifest(
            root,
            metadata_path=metadata_path,
            output_path=output_path,
        )
    assert not output_path.exists()


def test_cli_generate_and_verify_emit_machine_readable_results(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, metadata_path, output_path = _valid_inputs(tmp_path)

    assert (
        packaging_cli_main(
            [
                "generate",
                "--root",
                str(root),
                "--metadata",
                str(metadata_path),
                "--output",
                str(output_path),
            ]
        )
        == 0
    )
    generated = json.loads(capsys.readouterr().out)
    assert generated == {
        "command": "generate",
        "component_ids": ["app", "runtime"],
        "manifest": "release-manifest.json",
        "ok": True,
        "release_eligible": False,
        "sku": "BASE",
        "verified_file_count": 3,
    }

    assert (
        packaging_cli_main(
            [
                "verify",
                "--root",
                str(root),
                "--manifest",
                str(output_path),
            ]
        )
        == 0
    )
    verified = json.loads(capsys.readouterr().out)
    assert verified["command"] == "verify"
    assert verified["verified_file_count"] == 3

    (root / "_internal" / "a.dll").write_bytes(b"tampered")
    assert (
        packaging_cli_main(
            [
                "verify",
                "--root",
                str(root),
                "--manifest",
                str(output_path),
            ]
        )
        == 1
    )
    failure = json.loads(capsys.readouterr().err)
    assert failure["ok"] is False
    assert any("mismatch" in issue for issue in failure["issues"])
