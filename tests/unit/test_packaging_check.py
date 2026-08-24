from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from game_translator.infrastructure.packaging.check import run_packaging_check
from game_translator.infrastructure.packaging.command import run_packaging_check_command
from game_translator.infrastructure.packaging.resources import (
    PADDLE_MODEL_RUNTIME_FILE_NAMES,
    InstallResourceLocator,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
MIGRATION_SOURCE = (
    REPOSITORY_ROOT
    / "src"
    / "game_translator"
    / "infrastructure"
    / "persistence"
    / "migrations"
)


def _write(path: Path, data: bytes = b"test") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _stage_required_base_files(root: Path) -> None:
    for relative in (
        "GameTranslator.exe",
        "_internal/Qt6Core.dll",
        "_internal/Qt6Gui.dll",
        "_internal/Qt6Widgets.dll",
        "_internal/PySide6/plugins/platforms/qwindows.dll",
        "_internal/PySide6/plugins/imageformats/qjpeg.dll",
        "resources/templates/rosetta_chat.jinja",
        "THIRD_PARTY_NOTICES.txt",
        "licenses/test-license.txt",
    ):
        _write(root / relative)

    migration_root = root / "resources" / "migrations"
    for name in ("env.py", "script.py.mako"):
        destination = migration_root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(MIGRATION_SOURCE / name, destination)
    for source in sorted((MIGRATION_SOURCE / "versions").glob("*.py")):
        destination = migration_root / "versions" / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)

    for directory in (
        "PP-OCRv6_small_det",
        "PP-OCRv6_small_rec",
        "PP-OCRv6_tiny_det",
        "PP-OCRv6_tiny_rec",
    ):
        for file_name in PADDLE_MODEL_RUNTIME_FILE_NAMES:
            _write(root / "models" / "ocr" / directory / file_name)


def _manifest_payload(
    root: Path,
    *,
    sku: str = "BASE",
    release_eligible: bool = True,
) -> dict[str, object]:
    file_records = []
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        relative = path.relative_to(root).as_posix()
        data = path.read_bytes()
        file_records.append(
            {
                "path": relative,
                "size_bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "role": "TEST_PAYLOAD",
            }
        )
    return {
        "schema_version": 1,
        "product_version": "0.1.0-test",
        "source_commit": "contract-only-test",
        "target_architecture": "windows-x86_64",
        "sku": sku,
        "build_tools": [{"name": "python", "version": "3.11-test"}],
        "network_policy": "NO_INSTALL_DOWNLOADS",
        "data_preservation_policy": "PRESERVE_USER_DATA_BY_DEFAULT",
        "release_eligible": release_eligible,
        "components": [
            {
                "component_id": "app-base",
                "role": "APPLICATION",
                "required": True,
                "version": "test",
                "license_reference": "test-license",
                "redistribution_approved": True,
                "files": file_records,
            }
        ],
    }


def _write_manifest(
    root: Path,
    *,
    sku: str = "BASE",
    release_eligible: bool = True,
) -> None:
    payload = _manifest_payload(root, sku=sku, release_eligible=release_eligible)
    (root / "release-manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_full_local_manifest(root: Path, *, flatten_paths: bool = False) -> None:
    _write(root / "runtime" / "llama" / "llama-server.exe")
    _write(root / "models" / "llm" / "rosetta.gguf")
    if flatten_paths:
        _write(root / "runtime" / "llama" / "helper.dll")
        _write(root / "models" / "llm" / "readme.txt")

    payload = _manifest_payload(root, sku="FULL_LOCAL")
    app_component = payload["components"][0]  # type: ignore[index]
    app_files = app_component["files"]  # type: ignore[index]
    records = {record["path"]: record for record in app_files}
    component_paths = (
        ("runtime/llama/helper.dll", "models/llm/readme.txt")
        if flatten_paths
        else ("runtime/llama/llama-server.exe", "models/llm/rosetta.gguf")
    )
    for path in component_paths:
        app_files.remove(records[path])
    payload["components"].extend(  # type: ignore[union-attr]
        (
            {
                "component_id": "llama-runtime",
                "role": "LOCAL_AI_RUNTIME",
                "required": True,
                "version": "test",
                "license_reference": "MIT",
                "redistribution_approved": True,
                "files": [records[component_paths[0]]],
            },
            {
                "component_id": "rosetta-model",
                "role": "LOCAL_AI_MODEL",
                "required": True,
                "version": "test",
                "license_reference": "approved-model-license",
                "redistribution_approved": True,
                "files": [records[component_paths[1]]],
            },
        )
    )
    (root / "release-manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _resources(root: Path) -> InstallResourceLocator:
    return InstallResourceLocator.discover(install_root=root, packaged=True, frozen=False)


def test_packaging_check_verifies_base_without_loading_models(tmp_path: Path) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_manifest(root)

    report = run_packaging_check(_resources(root))

    assert report.passed
    assert report.sku == "BASE"
    assert report.no_model_load is True
    assert {check.check_id for check in report.checks} == {
        "manifest_tree",
        "release_identity",
        "release_eligibility",
        "component_policy",
        "rosetta_template",
        "migrations",
        "qt_native_runtime",
        "ocr_models",
        "third_party_notices",
        "full_local",
    }


def test_packaging_check_fails_noneligible_contract_payload(tmp_path: Path) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_manifest(root, release_eligible=False)

    report = run_packaging_check(_resources(root))

    assert not report.passed
    eligibility = next(
        check for check in report.checks if check.check_id == "release_eligibility"
    )
    assert eligibility.status == "FAIL"
    assert report.classification == "CONTRACT_ONLY / NON_GATE / NOT_EVALUATED"


def test_packaging_check_requires_each_exact_nonempty_ocr_runtime_file(
    tmp_path: Path,
) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    missing = root / "models" / "ocr" / "PP-OCRv6_small_det" / "inference.yml"
    empty = (
        root
        / "models"
        / "ocr"
        / "PP-OCRv6_tiny_rec"
        / "inference.pdiparams"
    )
    missing.unlink()
    empty.write_bytes(b"")
    _write_manifest(root)

    report = run_packaging_check(_resources(root))

    ocr_check = next(check for check in report.checks if check.check_id == "ocr_models")
    assert ocr_check.status == "FAIL"
    assert "PP-OCRv6_small_det/inference.yml" in ocr_check.detail
    assert "PP-OCRv6_tiny_rec/inference.pdiparams" in ocr_check.detail


def test_packaging_check_rejects_extra_declared_ocr_payload(tmp_path: Path) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    extra = root / "models" / "ocr" / "PP-OCRv6_small_rec" / "training.yml"
    _write(extra)
    _write_manifest(root)

    report = run_packaging_check(_resources(root))

    ocr_check = next(check for check in report.checks if check.check_id == "ocr_models")
    assert ocr_check.status == "FAIL"
    assert "unexpected OCR payload" in ocr_check.detail
    assert "PP-OCRv6_small_rec/training.yml" in ocr_check.detail


def test_packaging_check_reports_tampered_tree_before_resource_checks(tmp_path: Path) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_manifest(root)
    (root / "GameTranslator.exe").write_bytes(b"tampered")

    report = run_packaging_check(_resources(root))

    assert not report.passed
    assert [check.check_id for check in report.checks] == ["manifest_tree"]
    assert "mismatch" in report.checks[0].detail


def test_packaging_check_rejects_unexpected_migration_head_and_incomplete_full_local(
    tmp_path: Path,
) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_manifest(root, sku="FULL_LOCAL")

    report = run_packaging_check(
        _resources(root),
        expected_migration_head="9999_future",
    )

    assert not report.passed
    failures = {check.check_id for check in report.checks if check.status == "FAIL"}
    assert {"migrations", "component_policy", "full_local"} <= failures


def test_packaging_check_accepts_exact_full_local_component_ownership(
    tmp_path: Path,
) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_full_local_manifest(root)

    report = run_packaging_check(_resources(root))

    assert report.passed


def test_packaging_check_rejects_flattened_full_local_component_ownership(
    tmp_path: Path,
) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_full_local_manifest(root, flatten_paths=True)

    report = run_packaging_check(_resources(root))

    component_check = next(
        check for check in report.checks if check.check_id == "component_policy"
    )
    assert component_check.status == "FAIL"
    assert "omits its required path" in component_check.detail
    assert "wrong component" in component_check.detail


def test_packaging_check_command_emits_machine_json_and_exit_code(
    tmp_path: Path,
    capsys,
) -> None:
    root = tmp_path / "release"
    _stage_required_base_files(root)
    _write_manifest(root)

    exit_code = run_packaging_check_command(
        ("--packaging-check", "--no-model-load", "--install-root", str(root))
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["status"] == "PASS"
    assert payload["no_model_load"] is True
