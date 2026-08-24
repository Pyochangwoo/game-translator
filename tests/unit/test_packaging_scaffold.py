from __future__ import annotations

import configparser
import json
import os
import subprocess
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPOSITORY_ROOT / "pysidedeploy.spec"
BUILD_SCRIPT_PATH = REPOSITORY_ROOT / "packaging" / "build-windows.ps1"
INNO_SCRIPT_PATH = REPOSITORY_ROOT / "packaging" / "GameTranslator.iss"
METADATA_PATH = REPOSITORY_ROOT / "packaging" / "release-metadata.json"
OCR_ASSET_LOCK_PATH = REPOSITORY_ROOT / "packaging" / "ocr-asset-lock.json"


def _read_spec() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    with SPEC_PATH.open(encoding="utf-8") as stream:
        parser.read_file(stream)
    return parser


def test_pyside_deploy_is_standalone_and_uses_repository_entrypoint() -> None:
    spec = _read_spec()

    assert spec.get("app", "input_file") == "src/game_translator/__main__.py"
    assert spec.get("app", "project_dir") == "src/game_translator"
    assert spec.get("app", "title") == "GameTranslator"
    assert spec.get("nuitka", "mode") == "standalone"
    assert spec.get("nuitka", "mode") != "onefile"
    assert spec.get("python", "packages").split(",") == [
        "Nuitka==4.1.1",
        "ordered-set==4.1.0",
        "zstandard==0.25.0",
    ]


def test_pyside_deploy_declares_report_resources_and_dynamic_import_candidates() -> None:
    spec = _read_spec()
    extra_args = spec.get("nuitka", "extra_args").split()

    required_arguments = {
        "--output-filename=GameTranslator.exe",
        "--windows-console-mode=attach",
        "--msvc=14.3",
        "--disable-cache=all",
        "--report=build/phase18/reports/nuitka-compilation-report.xml",
        "--include-package=game_translator",
        "--include-package-data=game_translator",
        "--include-package=paddle",
        "--include-package=paddleocr",
        "--include-package=paddlex",
        "--include-package=alembic",
        "--include-package=sqlalchemy",
        "--include-module=cv2",
        "--include-module=pywintypes",
        "--include-module=win32gui",
        "--include-module=win32ui",
        "--include-module=win32con",
        "--include-module=win32cred",
        "--include-qt-plugins=platforms,imageformats,styles",
    }
    assert required_arguments <= set(extra_args)
    assert spec.get("qt", "modules").split(",") == ["Core", "Gui", "Widgets"]


def test_build_script_is_fail_closed_and_has_no_download_or_delete_commands() -> None:
    script = BUILD_SCRIPT_PATH.read_text(encoding="utf-8")
    lowered = script.casefold()

    assert 'join-path $reporoot ".venv\\scripts\\python.exe"' in lowered
    assert 'resolve-requiredtool -name "cl.exe"' in lowered
    assert 'resolve-requiredtool -name "dumpbin.exe"' in lowered
    assert 'resolve-requiredtool -name "iscc.exe"' in lowered
    assert 'resolve-requiredtool -name "signtool.exe"' in lowered
    assert "pip_no_index" in lowered
    assert "pyside6-deploy" in lowered
    assert "refusing to reuse or overwrite existing build output" in lowered
    assert "release_eligible=false" in lowered
    assert "game_translator.infrastructure.packaging.cli" in script
    assert '"generate", "--root"' in script
    assert '"verify", "--root"' in script
    assert '"--packaging-check"' in script
    assert '"--no-model-load"' in script
    assert "convertfrom-json" in lowered
    assert '$report.status -ne "pass"' in lowered
    assert "$report.no_model_load -ne $true" in lowered
    assert "releasebuild requires release_eligible=true" in lowered
    assert "releasebuild is blocked until a reparse-safe n-1 upgrade strategy" in lowered
    assert '$reportrootelement.completion -ne "yes"' in lowered
    assert '$reportrootelement.nuitka_version -ne "4.1.1"' in lowered
    assert '$reportrootelement.mode -ne "standalone"' in lowered
    assert '$reportpython.arch_name -ne "x86_64"' in lowered
    assert '$dumpbin "/headers" $standaloneexe' in lowered
    assert "assert-noreparsetree -path $standaloneroot" in lowered
    assert "assert-noreparsetree -path $stagingroot" in lowered
    assert "refusing to sign a pe file outside staging" in lowered
    assert "rev-parse head" in lowered
    assert "status --porcelain --untracked-files=all" in lowered
    assert "release and contract builds require a clean git worktree" in lowered
    assert "$metadata.source_commit = $currentsourcecommit" in lowered
    assert 'join-path $workroot "release-metadata.resolved.json"' in lowered
    assert '"--metadata", $generatedmetadatapath' in lowered
    assert "get-executableversion -path $cl" in lowered
    assert "get-executableversion -path $dumpbin" in lowered
    assert "get-executableversion -path $iscc" in lowered
    assert 'join-path $psscriptroot "ocr-asset-lock.json"' in lowered
    assert "assert-plainnonemptyfile -path $ocrassetlock" in lowered
    assert "$item.attributes -band [system.io.fileattributes]::reparsepoint" in lowered
    assert "$item.length -le 0" in lowered
    assert "must contain exactly 12 runtime file selectors" in lowered
    assert "missing or extra selector" in lowered
    assert "get-filehash -literalpath $assetsource -algorithm sha256" in lowered
    assert "ocr asset hash mismatch" in lowered
    assert "$expectedocrassethashes.add($assetentry.path, $assetentry.sha256)" in lowered
    assert "assert-plainnonemptyfile -path $stagedasset" in lowered
    assert "get-filehash -literalpath $stagedasset -algorithm sha256" in lowered
    assert "$expectedocrassethashes[$expectedassetpath]" in lowered
    assert "staged ocr asset hash mismatch" in lowered
    assert '"inference.json"' in script
    assert '"inference.pdiparams"' in script
    assert '"inference.yml"' in script
    assert "join-path $sourcemodeldirectory $filename" in lowered
    assert "-destination (join-path $destinationmodeldirectory $filename)" in lowered
    assert (
        "copy-item -literalpath (join-path $ocrmodelroot $directoryname)" not in lowered
    )
    copied_asset_index = lowered.index(
        "-destination (join-path $destinationmodeldirectory $filename)"
    )
    staged_hash_index = lowered.index(
        "get-filehash -literalpath $stagedasset -algorithm sha256"
    )
    notices_copy_index = lowered.index(
        "copy-item -literalpath $noticespath -destination $stagingroot"
    )
    assert copied_asset_index < staged_hash_index < notices_copy_index
    assert "full_local packaging is blocked" in lowered
    assert all(
        model_directory in script
        for model_directory in (
            "PP-OCRv6_small_det",
            "PP-OCRv6_small_rec",
            "PP-OCRv6_tiny_det",
            "PP-OCRv6_tiny_rec",
        )
    )

    forbidden_commands = (
        "invoke-webrequest",
        "start-bitstransfer",
        "curl.exe",
        "wget.exe",
        "pip install",
        "remove-item",
        "uninstalldelete",
    )
    assert all(command not in lowered for command in forbidden_commands)


def test_inno_setup_is_x64_per_user_offline_and_preserves_user_data() -> None:
    script = INNO_SCRIPT_PATH.read_text(encoding="utf-8")
    lowered = script.casefold()

    assert "privilegesrequired=lowest" in lowered
    assert "architecturesallowed=x64compatible" in lowered
    assert "architecturesinstallin64bitmode=x64compatible" in lowered
    assert "defaultdirname={localappdata}\\programs\\game translator" in lowered
    assert "disabledirpage=yes" in lowered
    assert "usepreviousappdir=no" in lowered
    assert '[files]' in lowered
    assert 'source: "{#sourceroot}\\*"' in lowered
    assert "recursesubdirs" in lowered
    assert "{autoprograms}\\game translator" in lowered
    assert "{autodesktop}\\game translator" in lowered
    assert "signtool=phase18" in lowered
    assert "signeduninstaller=yes" in lowered
    assert (
        "uninstallfilesdir={localappdata}\\programs\\game translator uninstall" in lowered
    )
    assert "function preparetoinstall" in lowered
    assert "if not isexpectedinstallroot()" in lowered
    assert "else if direxists(expandconstant('{app}'))" in lowered
    assert "in-place upgrade is blocked" in lowered
    assert "[installdelete]" not in lowered
    assert "uninstalldelete" not in lowered
    assert "{localappdata}\\gametranslator" not in lowered
    assert "http://" not in lowered
    assert "https://" not in lowered


def test_release_metadata_cannot_be_mistaken_for_release_payload() -> None:
    metadata = json.loads(METADATA_PATH.read_text(encoding="utf-8"))

    assert metadata["sku"] == "BASE"
    assert metadata["target_architecture"] == "windows-x86_64"
    assert metadata["release_eligible"] is False
    assert metadata["source_commit"] == "UNSET"
    assert metadata["components"] == []
    assert {tool["name"] for tool in metadata["build_tools"]} >= {
        "Python",
        "PySide6",
        "Nuitka",
        "MSVC",
        "dumpbin",
        "Inno Setup",
        "SignTool",
    }


def test_ocr_asset_lock_is_exact_but_intentionally_unapproved() -> None:
    lock = json.loads(OCR_ASSET_LOCK_PATH.read_text(encoding="utf-8"))
    expected_paths = {
        f"{directory}/{file_name}"
        for directory in (
            "PP-OCRv6_small_det",
            "PP-OCRv6_small_rec",
            "PP-OCRv6_tiny_det",
            "PP-OCRv6_tiny_rec",
        )
        for file_name in (
            "inference.json",
            "inference.pdiparams",
            "inference.yml",
        )
    }

    assert lock["schema_version"] == 1
    assert set(lock) == {
        "schema_version",
        "model_family",
        "revision",
        "provenance",
        "files",
    }
    assert lock["model_family"] == "PP-OCRv6"
    assert lock["revision"] == "UNSET"
    assert lock["provenance"] == "UNSET"
    assert {item["path"] for item in lock["files"]} == expected_paths
    assert len(lock["files"]) == 12
    assert all(set(item) == {"path", "sha256"} for item in lock["files"])
    assert {item["sha256"] for item in lock["files"]} == {"UNSET"}


@pytest.mark.skipif(os.name != "nt", reason="PowerShell parser is Windows-specific")
def test_build_script_parses_in_windows_powershell() -> None:
    command = (
        "$tokens = $null; $errors = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile("
        "$env:PACKAGING_SCRIPT_UNDER_TEST, [ref]$tokens, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { "
        "$errors | ForEach-Object { [Console]::Error.WriteLine($_.Message) }; exit 1 }"
    )
    environment = os.environ.copy()
    environment["PACKAGING_SCRIPT_UNDER_TEST"] = str(BUILD_SCRIPT_PATH)
    completed = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", command],
        check=False,
        capture_output=True,
        env=environment,
        text=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr
