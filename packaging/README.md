# Windows packaging scaffold

This directory is the Phase 18 contract scaffold. Its static and parser tests are
`CONTRACT_ONLY / NON_GATE / NOT_EVALUATED`; they are not evidence that a standalone installer
works on a clean Windows machine.

## Inputs

- Use only the project virtual environment at `.venv\Scripts\python.exe`.
- Preinstall the exact packages in `build-requirements.txt`; the build script never invokes pip.
- Start from an MSVC Developer PowerShell where `cl.exe` and `dumpbin.exe` are available.
- Put `ISCC.exe` and, for signed builds, `signtool.exe` on `PATH` or pass their explicit paths.
- Pass an approved OCR asset root containing the four directories named in
  `docs/packaging.md`. Reparse points and partial model sets are rejected.
- Pass `-OcrAssetLock` for an approved lock with exact revision/provenance and all twelve runtime
  file SHA-256 values. The checked-in `ocr-asset-lock.json` is an `UNSET` fail-closed template.
- Supply complete third-party license texts under `packaging/licenses/` before a build.

`FULL_LOCAL` is intentionally blocked until approved Windows llama runtime/GGUF assets and
redistribution metadata exist. The development WSL binary and GGUF are never build inputs.

## Manifest CLI contract

The build has one fixed manifest interface and does not execute a caller-supplied command:

```text
.\.venv\Scripts\python.exe -m game_translator.infrastructure.packaging.cli \
  generate --root <staging> \
  --metadata <build/phase18/work/release-metadata.resolved.json> \
  --output <staging/release-manifest.json>
.\.venv\Scripts\python.exe -m game_translator.infrastructure.packaging.cli \
  verify --root <staging> --manifest <staging/release-manifest.json>
```

The checked-in metadata is deliberately non-release-eligible and incomplete. Generation must
fail closed until every staged component and source path has approved metadata. For an actual
build, the script writes `build/phase18/work/release-metadata.resolved.json` and injects the clean
Git HEAD plus inspected native-tool versions; it never edits the tracked template. This prevents
an impossible self-referential Git hash while preserving exact manifest provenance. A generic
scaffold or tiny fake asset cannot be
mistaken for a release payload.

## Commands

From the repository root, after provisioning all inputs:

```powershell
.\packaging\build-windows.ps1 -CheckOnly -OcrModelRoot D:\approved-assets\ocr `
  -OcrAssetLock D:\approved-assets\ocr-asset-lock.json
.\packaging\build-windows.ps1 -DryRun -OcrModelRoot D:\approved-assets\ocr `
  -OcrAssetLock D:\approved-assets\ocr-asset-lock.json
.\packaging\build-windows.ps1 -OcrModelRoot D:\approved-assets\ocr `
  -OcrAssetLock D:\approved-assets\ocr-asset-lock.json `
  -SigningCertificateThumbprint <thumbprint> -TimestampUrl <approved-url>
```

`-CheckOnly` validates inputs without creating output. `-DryRun` prints the build stages without
running the compiler, copying assets, signing, generating a manifest, or invoking Inno Setup.
Staging and output paths are restricted to `build\phase18`; existing standalone/staging outputs
are never removed or silently reused.

The default is a non-release-eligible contract build. `-ReleaseBuild` remains fail-closed until a
reparse-safe N-1 upgrade strategy and removed-file Gate exist. A later audited release commit must
also set `release_eligible=true`, use signing, declare exact component inputs, and pass the staged
EXE packaging check. `-UnsignedContractBuild` is only for non-release artifacts.

The Inno installer is per-user, uses `{localappdata}\Programs\Game Translator`, and contains only
local `[Files]`. The default uninstall removes installer-owned files and shortcuts but never
deletes `%LOCALAPPDATA%\GameTranslator` user data. The scaffold does not recursively delete an
existing app tree during upgrade. The installer refuses an in-place upgrade, so the N-1 upgrade
Gate remains `NOT_EVALUATED`; uninstall/reinstall preserves the separate user-data root. Inno's
generated uninstaller state lives in a sibling directory outside the strict release-manifest tree.
