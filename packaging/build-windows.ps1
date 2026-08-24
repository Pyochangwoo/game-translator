[CmdletBinding()]
param(
    [ValidateSet("BASE", "FULL_LOCAL")]
    [string]$Sku = "BASE",
    [string]$OcrModelRoot = "",
    [string]$OcrAssetLock = "",
    [string]$StagingRoot = "",
    [string]$OutputRoot = "",
    [string]$InnoCompiler = "",
    [string]$SignTool = "",
    [string]$SigningCertificateThumbprint = "",
    [string]$TimestampUrl = "",
    [switch]$UnsignedContractBuild,
    [switch]$ReleaseBuild,
    [switch]$CheckOnly,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Resolve-AbsolutePath {
    param(
        [Parameter(Mandatory = $true)][string]$Value,
        [Parameter(Mandatory = $true)][string]$BasePath
    )

    if ([System.IO.Path]::IsPathRooted($Value)) {
        return [System.IO.Path]::GetFullPath($Value)
    }
    return [System.IO.Path]::GetFullPath((Join-Path $BasePath $Value))
}

function Test-IsStrictDescendant {
    param(
        [Parameter(Mandatory = $true)][string]$Child,
        [Parameter(Mandatory = $true)][string]$Parent
    )

    $parentPrefix = [System.IO.Path]::GetFullPath($Parent).TrimEnd("\", "/") + `
        [System.IO.Path]::DirectorySeparatorChar
    $childPath = [System.IO.Path]::GetFullPath($Child)
    return $childPath.StartsWith(
        $parentPrefix,
        [System.StringComparison]::OrdinalIgnoreCase
    )
}

function Assert-SafeBuildPath {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string]$AllowedRoot,
        [Parameter(Mandatory = $true)][string]$WorkspaceRoot,
        [Parameter(Mandatory = $true)][string]$UserDataRoot
    )

    if (-not (Test-IsStrictDescendant -Child $Path -Parent $AllowedRoot)) {
        throw "$Label must be a strict descendant of $AllowedRoot. Resolved path: $Path"
    }
    if (
        $Path.Equals($UserDataRoot, [System.StringComparison]::OrdinalIgnoreCase) -or
        (Test-IsStrictDescendant -Child $Path -Parent $UserDataRoot) -or
        (Test-IsStrictDescendant -Child $UserDataRoot -Parent $Path)
    ) {
        throw "$Label overlaps the protected user data root: $UserDataRoot"
    }
    Assert-NoReparsePathComponents -Path $Path -Anchor $WorkspaceRoot -Label $Label
}

function Assert-NoReparsePathComponents {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Anchor,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $anchorPath = [System.IO.Path]::GetFullPath($Anchor).TrimEnd("\", "/")
    $candidatePath = [System.IO.Path]::GetFullPath($Path)
    if (
        -not $candidatePath.Equals(
            $anchorPath,
            [System.StringComparison]::OrdinalIgnoreCase
        ) -and
        -not (Test-IsStrictDescendant -Child $candidatePath -Parent $anchorPath)
    ) {
        throw "$Label cannot be inspected outside workspace anchor: $anchorPath"
    }

    $current = $anchorPath
    if (Test-Path -LiteralPath $current) {
        $anchorItem = Get-Item -LiteralPath $current -Force
        if (($anchorItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Label workspace anchor is a reparse point: $current"
        }
    }
    $relative = $candidatePath.Substring($anchorPath.Length).TrimStart("\", "/")
    foreach ($part in ($relative -split "[\\/]")) {
        if (-not $part) {
            continue
        }
        $current = Join-Path $current $part
        if (-not (Test-Path -LiteralPath $current)) {
            continue
        }
        $item = Get-Item -LiteralPath $current -Force
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Label traverses a symlink or reparse point: $current"
        }
    }
}

function Resolve-RequiredTool {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [string]$ExplicitPath = ""
    )

    if ($ExplicitPath) {
        $resolved = Resolve-AbsolutePath -Value $ExplicitPath -BasePath $RepoRoot
        if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
            throw "$Name was not found at the explicit path: $resolved"
        }
        return $resolved
    }

    $command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue
    if ($null -eq $command) {
        throw "$Name was not found. Provision it before building; this script never downloads tools."
    }
    return $command.Source
}

function Assert-NoReparseTree {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $rootItem = Get-Item -LiteralPath $Path -Force
    if (($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw "$Label cannot be a symlink or reparse point: $Path"
    }
    $reparseItem = Get-ChildItem -LiteralPath $Path -Force -Recurse | Where-Object {
        ($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
    } | Select-Object -First 1
    if ($null -ne $reparseItem) {
        throw "$Label contains a symlink or reparse point: $($reparseItem.FullName)"
    }
}

function Assert-PlainDirectory {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        throw "$Label is missing: $Path"
    }
    $item = Get-Item -LiteralPath $Path -Force
    if (
        -not $item.PSIsContainer -or
        ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
    ) {
        throw "$Label must be a plain directory, not a reparse point: $Path"
    }
}

function Assert-PlainNonEmptyFile {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Label
    )

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "$Label is missing: $Path"
    }
    $item = Get-Item -LiteralPath $Path -Force
    if (
        $item.PSIsContainer -or
        ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 -or
        $item.Length -le 0
    ) {
        throw "$Label must be a plain, non-empty regular file: $Path"
    }
}

function Assert-ExactJsonProperties {
    param(
        [Parameter(Mandatory = $true)][object]$Value,
        [Parameter(Mandatory = $true)][string[]]$Expected,
        [Parameter(Mandatory = $true)][string]$Label
    )

    $actual = @($Value.PSObject.Properties.Name)
    $missing = @($Expected | Where-Object { $actual -cnotcontains $_ })
    $extra = @($actual | Where-Object { $Expected -cnotcontains $_ })
    if ($missing.Count -gt 0 -or $extra.Count -gt 0) {
        throw "$Label has unexpected JSON fields. missing=$($missing -join ','); extra=$($extra -join ',')"
    }
}

function Get-DistributionVersion {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$Distribution
    )

    $version = & $Python -c (
        "import importlib.metadata as m; " +
        "name='$Distribution'.casefold(); " +
        "print(next((d.version for d in m.distributions() " +
        "if (d.metadata.get('Name') or '').casefold() == name), '__MISSING__'))"
    )
    if ($LASTEXITCODE -ne 0 -or $version -eq "__MISSING__") {
        throw "Python distribution is missing: $Distribution"
    }
    return ($version | Select-Object -Last 1).Trim()
}

function Assert-DistributionVersion {
    param(
        [Parameter(Mandatory = $true)][string]$Python,
        [Parameter(Mandatory = $true)][string]$Distribution,
        [Parameter(Mandatory = $true)][string]$ExpectedVersion
    )

    $actualVersion = Get-DistributionVersion -Python $Python -Distribution $Distribution
    if ($actualVersion -ne $ExpectedVersion) {
        throw "$Distribution must be $ExpectedVersion, but $actualVersion is installed."
    }
}

function Get-ExecutableVersion {
    param(
        [Parameter(Mandatory = $true)][string]$Path
    )

    $versionInfo = (Get-Item -LiteralPath $Path).VersionInfo
    $parts = @(
        $versionInfo.FileMajorPart,
        $versionInfo.FileMinorPart,
        $versionInfo.FileBuildPart,
        $versionInfo.FilePrivatePart
    )
    if ($parts | Where-Object { $_ -lt 0 }) {
        throw "Executable has invalid version metadata: $Path"
    }
    return $parts -join "."
}

function Invoke-Checked {
    param(
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )

    Write-Host ("[phase18] {0} {1}" -f $Executable, ($Arguments -join " "))
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "External command failed with exit code ${LASTEXITCODE}: $Executable"
    }
}

function Invoke-PackagingDiagnostic {
    param(
        [Parameter(Mandatory = $true)][string]$Executable
    )

    Write-Host "[phase18] $Executable --packaging-check --no-model-load"
    $output = & $Executable "--packaging-check" "--no-model-load"
    if ($LASTEXITCODE -ne 0) {
        throw "Staged packaging check failed with exit code $LASTEXITCODE."
    }
    $jsonText = $output -join [Environment]::NewLine
    try {
        $report = $jsonText | ConvertFrom-Json
    } catch {
        throw "Staged packaging check did not return one valid JSON document."
    }
    if ($report.schema_version -ne 1 -or $report.status -ne "PASS") {
        throw "Staged packaging check returned a non-passing report."
    }
    if ($report.no_model_load -ne $true) {
        throw "Staged packaging check violated the no-model-load contract."
    }
}

function Copy-DirectoryContents {
    param(
        [Parameter(Mandatory = $true)][string]$Source,
        [Parameter(Mandatory = $true)][string]$Destination
    )

    New-Item -ItemType Directory -Path $Destination | Out-Null
    foreach ($item in Get-ChildItem -LiteralPath $Source -Force) {
        Copy-Item -LiteralPath $item.FullName -Destination $Destination -Recurse
    }
}

$RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$AllowedBuildRoot = [System.IO.Path]::GetFullPath((Join-Path $RepoRoot "build\phase18"))
$ProtectedUserDataRoot = [System.IO.Path]::GetFullPath(
    (Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "GameTranslator")
)
if (-not $StagingRoot) {
    $StagingRoot = Join-Path $AllowedBuildRoot ("staging\" + $Sku)
}
if (-not $OutputRoot) {
    $OutputRoot = Join-Path $AllowedBuildRoot "installer"
}
$StagingRoot = Resolve-AbsolutePath -Value $StagingRoot -BasePath $RepoRoot
$OutputRoot = Resolve-AbsolutePath -Value $OutputRoot -BasePath $RepoRoot
$NuitkaOutputRoot = [System.IO.Path]::GetFullPath((Join-Path $AllowedBuildRoot "nuitka"))
$StandaloneRoot = [System.IO.Path]::GetFullPath(
    (Join-Path $NuitkaOutputRoot "GameTranslator.dist")
)
$CompilationReport = [System.IO.Path]::GetFullPath(
    (Join-Path $AllowedBuildRoot "reports\nuitka-compilation-report.xml")
)
$GeneratedDeploymentRoot = [System.IO.Path]::GetFullPath(
    (Join-Path $RepoRoot "src\game_translator\deployment")
)

Assert-SafeBuildPath -Path $StagingRoot -Label "StagingRoot" `
    -AllowedRoot $AllowedBuildRoot -WorkspaceRoot $RepoRoot `
    -UserDataRoot $ProtectedUserDataRoot
Assert-SafeBuildPath -Path $OutputRoot -Label "OutputRoot" `
    -AllowedRoot $AllowedBuildRoot -WorkspaceRoot $RepoRoot `
    -UserDataRoot $ProtectedUserDataRoot
Assert-SafeBuildPath -Path $NuitkaOutputRoot -Label "NuitkaOutputRoot" `
    -AllowedRoot $AllowedBuildRoot -WorkspaceRoot $RepoRoot `
    -UserDataRoot $ProtectedUserDataRoot
if (
    (Test-IsStrictDescendant -Child $StagingRoot -Parent $OutputRoot) -or
    (Test-IsStrictDescendant -Child $OutputRoot -Parent $StagingRoot) -or
    $StagingRoot.Equals($OutputRoot, [System.StringComparison]::OrdinalIgnoreCase)
) {
    throw "StagingRoot and OutputRoot must not overlap."
}
$ExpectedGeneratedParent = [System.IO.Path]::GetFullPath(
    (Join-Path $RepoRoot "src\game_translator")
)
if (-not (Test-IsStrictDescendant -Child $GeneratedDeploymentRoot -Parent $ExpectedGeneratedParent)) {
    throw "Unexpected pyside6-deploy working directory: $GeneratedDeploymentRoot"
}
if ($Sku -eq "FULL_LOCAL") {
    throw "FULL_LOCAL packaging is blocked until approved Windows llama runtime/GGUF assets and redistribution metadata exist."
}

$VenvPython = [System.IO.Path]::GetFullPath(
    (Join-Path $RepoRoot ".venv\Scripts\python.exe")
)
if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    throw "Repository venv Python is missing: $VenvPython"
}
$PythonVersion = & $VenvPython -c "import platform; print(platform.python_version())"
if ($LASTEXITCODE -ne 0 -or $PythonVersion -ne "3.11.16") {
    throw "The release build requires repository Python 3.11.16."
}
$PythonBits = & $VenvPython -c "import struct; print(struct.calcsize('P') * 8)"
if ($LASTEXITCODE -ne 0 -or $PythonBits -ne "64") {
    throw "The release build requires 64-bit Python."
}
$PackageOrigin = & $VenvPython -c `
    "import game_translator, pathlib; print(pathlib.Path(game_translator.__file__).resolve())"
if ($LASTEXITCODE -ne 0) {
    throw "game_translator is not importable from the repository venv."
}
$ExpectedSourceRoot = [System.IO.Path]::GetFullPath((Join-Path $RepoRoot "src"))
if (-not (Test-IsStrictDescendant -Child $PackageOrigin.Trim() -Parent $ExpectedSourceRoot)) {
    throw "game_translator must resolve from this repository: $PackageOrigin"
}

Assert-DistributionVersion -Python $VenvPython -Distribution "PySide6" `
    -ExpectedVersion "6.11.1"
Assert-DistributionVersion -Python $VenvPython -Distribution "Nuitka" `
    -ExpectedVersion "4.1.1"
Assert-DistributionVersion -Python $VenvPython -Distribution "ordered-set" `
    -ExpectedVersion "4.1.0"
Assert-DistributionVersion -Python $VenvPython -Distribution "zstandard" `
    -ExpectedVersion "0.25.0"

$DeployScriptOutput = & $VenvPython -c `
    "import pathlib, PySide6; print(pathlib.Path(PySide6.__file__).parent / 'scripts' / 'deploy.py')"
if ($LASTEXITCODE -ne 0) {
    throw "Unable to locate the installed pyside6-deploy script."
}
$DeployScript = [System.IO.Path]::GetFullPath($DeployScriptOutput.Trim())
if (-not (Test-Path -LiteralPath $DeployScript -PathType Leaf)) {
    throw "pyside6-deploy is missing: $DeployScript"
}

$Cl = Resolve-RequiredTool -Name "cl.exe"
$Dumpbin = Resolve-RequiredTool -Name "dumpbin.exe"
$Iscc = Resolve-RequiredTool -Name "ISCC.exe" -ExplicitPath $InnoCompiler
$Git = Resolve-RequiredTool -Name "git.exe"
if (-not $UnsignedContractBuild) {
    $ResolvedSignTool = Resolve-RequiredTool -Name "signtool.exe" -ExplicitPath $SignTool
    if (-not $SigningCertificateThumbprint) {
        throw "SigningCertificateThumbprint is required for a signed build."
    }
    if (-not $TimestampUrl) {
        throw "TimestampUrl is required for a signed build."
    }
    if ($SigningCertificateThumbprint -notmatch "\A[0-9A-Fa-f]{40}\z") {
        throw "SigningCertificateThumbprint must be exactly 40 hexadecimal characters."
    }
    $ParsedTimestampUri = $null
    if (
        -not [System.Uri]::TryCreate(
            $TimestampUrl,
            [System.UriKind]::Absolute,
            [ref]$ParsedTimestampUri
        ) -or
        $ParsedTimestampUri.Scheme -ne "https"
    ) {
        throw "TimestampUrl must be an absolute HTTPS URL."
    }
} else {
    $ResolvedSignTool = ""
}
if ($ReleaseBuild -and $UnsignedContractBuild) {
    throw "ReleaseBuild cannot use UnsignedContractBuild."
}
if ($ReleaseBuild) {
    throw "ReleaseBuild is blocked until a reparse-safe N-1 upgrade strategy and removed-file Gate exist."
}

if (-not $OcrModelRoot) {
    throw "OcrModelRoot is required; development Paddle caches are not implicit build inputs."
}
$OcrModelRoot = Resolve-AbsolutePath -Value $OcrModelRoot -BasePath $RepoRoot
Assert-PlainDirectory -Path $OcrModelRoot -Label "Approved OCR asset root"
$OcrDirectories = @(
    "PP-OCRv6_small_det",
    "PP-OCRv6_small_rec",
    "PP-OCRv6_tiny_det",
    "PP-OCRv6_tiny_rec"
)
$OcrRuntimeFiles = @(
    "inference.json",
    "inference.pdiparams",
    "inference.yml"
)
foreach ($directoryName in $OcrDirectories) {
    $modelDirectory = Join-Path $OcrModelRoot $directoryName
    Assert-PlainDirectory -Path $modelDirectory `
        -Label "Required OCR model directory"
    foreach ($fileName in $OcrRuntimeFiles) {
        Assert-PlainNonEmptyFile -Path (Join-Path $modelDirectory $fileName) `
            -Label "Required OCR runtime file"
    }
}

if (-not $OcrAssetLock) {
    $OcrAssetLock = Join-Path $PSScriptRoot "ocr-asset-lock.json"
}
$OcrAssetLock = Resolve-AbsolutePath -Value $OcrAssetLock -BasePath $RepoRoot
Assert-PlainNonEmptyFile -Path $OcrAssetLock -Label "Approved OCR asset lock"
try {
    $OcrAssetMetadata = Get-Content -LiteralPath $OcrAssetLock -Raw | ConvertFrom-Json
} catch {
    throw "OCR asset lock must be valid JSON: $OcrAssetLock"
}
Assert-ExactJsonProperties -Value $OcrAssetMetadata `
    -Expected @("schema_version", "model_family", "revision", "provenance", "files") `
    -Label "OCR asset lock"
if ($OcrAssetMetadata.schema_version -ne 1) {
    throw "OCR asset lock schema_version must be 1."
}
if ($OcrAssetMetadata.model_family -ne "PP-OCRv6") {
    throw "OCR asset lock model_family must be PP-OCRv6."
}
foreach ($fieldName in @("revision", "provenance")) {
    $fieldValue = $OcrAssetMetadata.$fieldName
    if (
        $fieldValue -isnot [string] -or
        -not $fieldValue.Trim() -or
        $fieldValue -ne $fieldValue.Trim() -or
        $fieldValue -in @("UNSET", "UNKNOWN", "TBD")
    ) {
        throw "OCR asset lock $fieldName must be approved non-placeholder text."
    }
}
$ExpectedOcrAssetPaths = @(
    foreach ($directoryName in $OcrDirectories) {
        foreach ($fileName in $OcrRuntimeFiles) {
            "$directoryName/$fileName"
        }
    }
)
$OcrAssetEntries = @($OcrAssetMetadata.files)
if ($OcrAssetEntries.Count -ne $ExpectedOcrAssetPaths.Count) {
    throw "OCR asset lock must contain exactly 12 runtime file selectors."
}
$SeenOcrAssetPaths = [System.Collections.Generic.HashSet[string]]::new(
    [System.StringComparer]::Ordinal
)
$ExpectedOcrAssetHashes = [System.Collections.Generic.Dictionary[string,string]]::new(
    [System.StringComparer]::Ordinal
)
foreach ($assetEntry in $OcrAssetEntries) {
    Assert-ExactJsonProperties -Value $assetEntry `
        -Expected @("path", "sha256") -Label "OCR asset lock file entry"
    if ($assetEntry.path -isnot [string] -or $ExpectedOcrAssetPaths -cnotcontains $assetEntry.path) {
        throw "OCR asset lock contains a missing or extra selector: $($assetEntry.path)"
    }
    if (-not $SeenOcrAssetPaths.Add($assetEntry.path)) {
        throw "OCR asset lock contains a duplicate selector: $($assetEntry.path)"
    }
    if ($assetEntry.sha256 -isnot [string] -or $assetEntry.sha256 -notmatch "\A[0-9a-f]{64}\z") {
        throw "OCR asset lock contains an unresolved or invalid SHA-256: $($assetEntry.path)"
    }
    $assetSource = Join-Path $OcrModelRoot ($assetEntry.path.Replace("/", "\"))
    Assert-PlainNonEmptyFile -Path $assetSource -Label "Locked OCR runtime file"
    $actualHash = (Get-FileHash -LiteralPath $assetSource -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -cne $assetEntry.sha256) {
        throw "OCR asset hash mismatch: $($assetEntry.path)"
    }
    $ExpectedOcrAssetHashes.Add($assetEntry.path, $assetEntry.sha256)
}
foreach ($expectedAssetPath in $ExpectedOcrAssetPaths) {
    if (-not $SeenOcrAssetPaths.Contains($expectedAssetPath)) {
        throw "OCR asset lock is missing selector: $expectedAssetPath"
    }
}

$LicenseRoot = Join-Path $PSScriptRoot "licenses"
if (-not (Test-Path -LiteralPath $LicenseRoot -PathType Container)) {
    throw "Third-party license texts are missing: $LicenseRoot"
}
Assert-NoReparseTree -Path $LicenseRoot -Label "License root"
$LicenseFiles = Get-ChildItem -LiteralPath $LicenseRoot -File -Recurse
if ($LicenseFiles.Count -eq 0) {
    throw "Third-party license texts are empty: $LicenseRoot"
}

$SpecPath = Join-Path $RepoRoot "pysidedeploy.spec"
$InnoScript = Join-Path $PSScriptRoot "GameTranslator.iss"
$MetadataPath = Join-Path $PSScriptRoot "release-metadata.json"
$NoticesPath = Join-Path $RepoRoot "THIRD_PARTY_NOTICES.txt"
foreach ($requiredFile in @($SpecPath, $InnoScript, $MetadataPath, $NoticesPath)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "Required packaging input is missing: $requiredFile"
    }
}
$SpecText = Get-Content -LiteralPath $SpecPath -Raw
if ($SpecText -notmatch "(?m)^mode\s*=\s*standalone\s*$") {
    throw "pysidedeploy.spec must use Nuitka standalone mode."
}
if ($SpecText -notmatch "(?m)^input_file\s*=\s*src/game_translator/__main__\.py\s*$") {
    throw "pysidedeploy.spec has an unexpected application entry point."
}

$Metadata = Get-Content -LiteralPath $MetadataPath -Raw | ConvertFrom-Json
if ($Metadata.sku -ne $Sku) {
    throw "release-metadata.json SKU does not match the requested SKU."
}
if ($ReleaseBuild) {
    if ($Metadata.release_eligible -ne $true) {
        throw "ReleaseBuild requires release_eligible=true metadata."
    }
} elseif ($Metadata.release_eligible -ne $false) {
    throw "A contract build requires release_eligible=false metadata."
}
$CurrentSourceCommit = (& $Git -C $RepoRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $CurrentSourceCommit -notmatch "\A[0-9a-f]{40}\z") {
    throw "Unable to resolve the exact Git source commit."
}
if (
    $Metadata.source_commit -ne "UNSET" -and
    $Metadata.source_commit -ne $CurrentSourceCommit
) {
    throw "release-metadata.json source_commit does not match Git HEAD."
}
$Metadata.source_commit = $CurrentSourceCommit
$DirtyTree = & $Git -C $RepoRoot status --porcelain --untracked-files=all
if ($LASTEXITCODE -ne 0) {
    throw "Unable to inspect Git worktree status."
}
if ($DirtyTree) {
    throw "Release and contract builds require a clean Git worktree."
}
$ExpectedMetadataToolVersions = @{
    "Python" = "3.11.16"
    "PySide6" = "6.11.1"
    "Nuitka" = "4.1.1"
    "ordered-set" = "4.1.0"
    "zstandard" = "0.25.0"
}
foreach ($toolName in $ExpectedMetadataToolVersions.Keys) {
    $matchingTools = @($Metadata.build_tools | Where-Object { $_.name -eq $toolName })
    if ($matchingTools.Count -ne 1) {
        throw "release-metadata.json must contain build tool exactly once: $toolName"
    }
    if ($matchingTools[0].version -ne $ExpectedMetadataToolVersions[$toolName]) {
        throw "release-metadata.json build tool version mismatch: $toolName"
    }
}
$ExpectedNativeToolVersions = @{
    "MSVC" = Get-ExecutableVersion -Path $Cl
    "dumpbin" = Get-ExecutableVersion -Path $Dumpbin
    "Inno Setup" = Get-ExecutableVersion -Path $Iscc
    "SignTool" = if ($UnsignedContractBuild) {
        "NOT_USED"
    } else {
        Get-ExecutableVersion -Path $ResolvedSignTool
    }
}
foreach ($toolName in $ExpectedNativeToolVersions.Keys) {
    $matchingTools = @($Metadata.build_tools | Where-Object { $_.name -eq $toolName })
    if ($matchingTools.Count -ne 1) {
        throw "release-metadata.json must contain native tool exactly once: $toolName"
    }
    if (
        $matchingTools[0].version -ne "UNSET" -and
        $matchingTools[0].version -ne $ExpectedNativeToolVersions[$toolName]
    ) {
        throw "release-metadata.json native tool version mismatch: $toolName"
    }
    $matchingTools[0].version = $ExpectedNativeToolVersions[$toolName]
}
$UnsetBuildTool = $Metadata.build_tools | Where-Object { $_.version -eq "UNSET" } | `
    Select-Object -First 1
if ($null -ne $UnsetBuildTool) {
    throw "Derived release metadata has an UNSET build tool version: $($UnsetBuildTool.name)"
}
$ProductVersion = Get-DistributionVersion -Python $VenvPython -Distribution "game-translator"
if ($Metadata.product_version -ne $ProductVersion) {
    throw "release-metadata.json product_version does not match game-translator."
}
if ($null -eq $Metadata.components -or $Metadata.components.Count -eq 0) {
    throw "release-metadata.json has no component/path inputs; refusing an incomplete release tree."
}

$ManifestModuleCheck = & $VenvPython -c `
    "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('game_translator.infrastructure.packaging.cli') else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "The fixed manifest CLI is unavailable: game_translator.infrastructure.packaging.cli"
}

Write-Host "[phase18] Python: $VenvPython ($PythonVersion)"
Write-Host "[phase18] MSVC: $Cl"
Write-Host "[phase18] dumpbin: $Dumpbin"
Write-Host "[phase18] Inno Setup: $Iscc"
Write-Host "[phase18] staging: $StagingRoot"
Write-Host "[phase18] installer output: $OutputRoot"
Write-Host "[phase18] OCR asset lock: $OcrAssetLock"

if ($CheckOnly) {
    Write-Host "[phase18] Check-only completed. No output was created."
    exit 0
}

if ($DryRun) {
    Write-Host "[phase18] DRY RUN: pyside6-deploy standalone -> $StandaloneRoot"
    Write-Host "[phase18] DRY RUN: stage app/resources/OCR/licenses -> $StagingRoot"
    Write-Host "[phase18] DRY RUN: sign inner PE files before manifest generation"
    Write-Host "[phase18] DRY RUN: fixed manifest CLI generate, then verify"
    Write-Host "[phase18] DRY RUN: staged EXE packaging-check without model loading"
    Write-Host "[phase18] DRY RUN: ISCC per-user installer -> $OutputRoot"
    Write-Host "[phase18] DRY RUN: sign and verify the final installer"
    exit 0
}

foreach ($newOutput in @(
    $GeneratedDeploymentRoot,
    $StandaloneRoot,
    $CompilationReport,
    $StagingRoot
)) {
    if (Test-Path -LiteralPath $newOutput) {
        throw "Refusing to reuse or overwrite existing build output: $newOutput"
    }
}

$ReportRoot = Join-Path $AllowedBuildRoot "reports"
$WorkRoot = Join-Path $AllowedBuildRoot "work"
New-Item -ItemType Directory -Path $NuitkaOutputRoot -Force | Out-Null
New-Item -ItemType Directory -Path $ReportRoot -Force | Out-Null
New-Item -ItemType Directory -Path $WorkRoot -Force | Out-Null
$GeneratedSpec = Join-Path $WorkRoot "pysidedeploy.spec"
if (Test-Path -LiteralPath $GeneratedSpec) {
    throw "Refusing to overwrite generated build config: $GeneratedSpec"
}
$GeneratedMetadataPath = Join-Path $WorkRoot "release-metadata.resolved.json"
if (Test-Path -LiteralPath $GeneratedMetadataPath) {
    throw "Refusing to overwrite derived release metadata: $GeneratedMetadataPath"
}
$GeneratedSpecText = Get-Content -LiteralPath $SpecPath -Raw
$GeneratedSpecText = $GeneratedSpecText -replace `
    "(?m)^project_dir\s*=.*$", `
    ("project_dir = " + (Join-Path $RepoRoot "src\game_translator").Replace("\", "/"))
$GeneratedSpecText = $GeneratedSpecText -replace `
    "(?m)^input_file\s*=.*$", `
    ("input_file = " + (Join-Path $RepoRoot "src\game_translator\__main__.py").Replace("\", "/"))
$GeneratedSpecText = $GeneratedSpecText -replace `
    "(?m)^exec_directory\s*=.*$", `
    ("exec_directory = " + $NuitkaOutputRoot.Replace("\", "/"))
$GeneratedSpecText = $GeneratedSpecText -replace `
    "(?m)^python_path\s*=.*$", ("python_path = " + $VenvPython.Replace("\", "/"))
[System.IO.File]::WriteAllText(
    $GeneratedSpec,
    $GeneratedSpecText,
    [System.Text.UTF8Encoding]::new($false)
)
[System.IO.File]::WriteAllText(
    $GeneratedMetadataPath,
    (($Metadata | ConvertTo-Json -Depth 100) + [Environment]::NewLine),
    [System.Text.UTF8Encoding]::new($false)
)

$PreviousPipNoIndex = $env:PIP_NO_INDEX
$PreviousPipVersionCheck = $env:PIP_DISABLE_PIP_VERSION_CHECK
$env:PIP_NO_INDEX = "1"
$env:PIP_DISABLE_PIP_VERSION_CHECK = "1"
try {
    Push-Location $RepoRoot
    try {
        Invoke-Checked -Executable $VenvPython -Arguments @(
            $DeployScript,
            "--config-file",
            $GeneratedSpec,
            "--force"
        )
    } finally {
        Pop-Location
    }
} finally {
    $env:PIP_NO_INDEX = $PreviousPipNoIndex
    $env:PIP_DISABLE_PIP_VERSION_CHECK = $PreviousPipVersionCheck
}

if (-not (Test-Path -LiteralPath $StandaloneRoot -PathType Container)) {
    throw "pyside6-deploy did not produce the expected standalone directory: $StandaloneRoot"
}
$StandaloneExe = Join-Path $StandaloneRoot "GameTranslator.exe"
if (-not (Test-Path -LiteralPath $StandaloneExe -PathType Leaf)) {
    throw "The standalone executable is missing: $StandaloneExe"
}
Assert-NoReparseTree -Path $StandaloneRoot -Label "Nuitka standalone output"
if (-not (Test-Path -LiteralPath $CompilationReport -PathType Leaf)) {
    throw "Nuitka compilation report is missing: $CompilationReport"
}
try {
    [xml]$CompilationReportXml = Get-Content -LiteralPath $CompilationReport -Raw
} catch {
    throw "Nuitka compilation report is not well-formed XML: $CompilationReport"
}
$ReportRootElement = $CompilationReportXml.DocumentElement
if ($ReportRootElement.Name -ne "nuitka-compilation-report") {
    throw "Unexpected Nuitka compilation report root: $($ReportRootElement.Name)"
}
if ($ReportRootElement.completion -ne "yes") {
    throw "Nuitka compilation did not complete successfully: $($ReportRootElement.completion)"
}
if ($ReportRootElement.nuitka_version -ne "4.1.1") {
    throw "Unexpected Nuitka report version: $($ReportRootElement.nuitka_version)"
}
if ($ReportRootElement.mode -ne "standalone") {
    throw "Nuitka report is not standalone mode: $($ReportRootElement.mode)"
}
$ReportPython = $ReportRootElement.SelectSingleNode("python")
if (
    $null -eq $ReportPython -or
    $ReportPython.os_name -ne "Windows" -or
    $ReportPython.arch_name -ne "x86_64" -or
    $ReportPython.python_version -ne "3.11.16"
) {
    throw "Nuitka report has an unexpected Python/Windows architecture."
}
$ReportOutput = $ReportRootElement.SelectSingleNode("output")
if (
    $null -eq $ReportOutput -or
    -not $ReportOutput.run_filename.EndsWith(
        "GameTranslator.exe",
        [System.StringComparison]::OrdinalIgnoreCase
    )
) {
    throw "Nuitka report has an unexpected output executable."
}
$PysidePlugin = $ReportRootElement.SelectSingleNode("plugins/plugin[@name='pyside6']")
if ($null -eq $PysidePlugin) {
    throw "Nuitka report does not contain the required pyside6 plugin."
}
$DumpbinHeaders = & $Dumpbin "/headers" $StandaloneExe
if ($LASTEXITCODE -ne 0) {
    throw "dumpbin could not inspect the standalone executable."
}
if (($DumpbinHeaders -join [Environment]::NewLine) -notmatch "(?im)^\s*8664 machine \(x64\)\s*$") {
    throw "The standalone executable is not an x64 PE image."
}

Copy-DirectoryContents -Source $StandaloneRoot -Destination $StagingRoot
$MigrationDestination = Join-Path $StagingRoot "resources\migrations"
$MigrationVersionDestination = Join-Path $MigrationDestination "versions"
New-Item -ItemType Directory -Path $MigrationVersionDestination -Force | Out-Null
$MigrationSource = Join-Path $RepoRoot `
    "src\game_translator\infrastructure\persistence\migrations"
foreach ($migrationFile in @("__init__.py", "env.py", "script.py.mako")) {
    Copy-Item -LiteralPath (Join-Path $MigrationSource $migrationFile) `
        -Destination $MigrationDestination
}
foreach ($revision in Get-ChildItem -LiteralPath (Join-Path $MigrationSource "versions") `
    -File -Filter "*.py") {
    Copy-Item -LiteralPath $revision.FullName -Destination $MigrationVersionDestination
}
$TemplateDestination = Join-Path $StagingRoot "resources\templates"
New-Item -ItemType Directory -Path $TemplateDestination -Force | Out-Null
Copy-Item -LiteralPath (
    Join-Path $RepoRoot `
        "src\game_translator\infrastructure\ai\templates\rosetta_chat.jinja"
) -Destination (Join-Path $TemplateDestination "rosetta_chat.jinja")

$OcrDestination = Join-Path $StagingRoot "models\ocr"
New-Item -ItemType Directory -Path $OcrDestination -Force | Out-Null
foreach ($directoryName in $OcrDirectories) {
    $sourceModelDirectory = Join-Path $OcrModelRoot $directoryName
    $destinationModelDirectory = Join-Path $OcrDestination $directoryName
    New-Item -ItemType Directory -Path $destinationModelDirectory | Out-Null
    foreach ($fileName in $OcrRuntimeFiles) {
        Copy-Item -LiteralPath (Join-Path $sourceModelDirectory $fileName) `
            -Destination (Join-Path $destinationModelDirectory $fileName)
    }
}
foreach ($expectedAssetPath in $ExpectedOcrAssetPaths) {
    $stagedAsset = Join-Path $OcrDestination ($expectedAssetPath.Replace("/", "\"))
    Assert-PlainNonEmptyFile -Path $stagedAsset -Label "Staged OCR runtime file"
    $stagedAssetHash = (
        Get-FileHash -LiteralPath $stagedAsset -Algorithm SHA256
    ).Hash.ToLowerInvariant()
    if ($stagedAssetHash -cne $ExpectedOcrAssetHashes[$expectedAssetPath]) {
        throw "Staged OCR asset hash mismatch: $expectedAssetPath"
    }
}
Copy-Item -LiteralPath $NoticesPath -Destination $StagingRoot
Copy-Item -LiteralPath $LicenseRoot -Destination (Join-Path $StagingRoot "licenses") -Recurse
Assert-NoReparseTree -Path $StagingRoot -Label "Completed staging root"

if (-not $UnsignedContractBuild) {
    $PeFiles = Get-ChildItem -LiteralPath $StagingRoot -Recurse -File | Where-Object {
        $_.Extension -in @(".exe", ".dll", ".pyd")
    }
    $ResolvedStagingRoot = (Resolve-Path -LiteralPath $StagingRoot).Path
    foreach ($peFile in $PeFiles) {
        if (($peFile.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to sign a reparse-point PE file: $($peFile.FullName)"
        }
        $ResolvedPeFile = (Resolve-Path -LiteralPath $peFile.FullName).Path
        if (-not (Test-IsStrictDescendant -Child $ResolvedPeFile -Parent $ResolvedStagingRoot)) {
            throw "Refusing to sign a PE file outside staging: $ResolvedPeFile"
        }
        Invoke-Checked -Executable $ResolvedSignTool -Arguments @(
            "sign", "/sha1", $SigningCertificateThumbprint,
            "/fd", "SHA256", "/td", "SHA256", "/tr", $TimestampUrl,
            $peFile.FullName
        )
        Invoke-Checked -Executable $ResolvedSignTool -Arguments @(
            "verify", "/pa", "/all", "/v", $peFile.FullName
        )
    }
}

$ManifestPath = Join-Path $StagingRoot "release-manifest.json"
Invoke-Checked -Executable $VenvPython -Arguments @(
    "-m", "game_translator.infrastructure.packaging.cli",
    "generate", "--root", $StagingRoot, "--metadata", $GeneratedMetadataPath,
    "--output", $ManifestPath
)
Invoke-Checked -Executable $VenvPython -Arguments @(
    "-m", "game_translator.infrastructure.packaging.cli",
    "verify", "--root", $StagingRoot, "--manifest", $ManifestPath
)
$StagedExecutable = Join-Path $StagingRoot "GameTranslator.exe"
Invoke-PackagingDiagnostic -Executable $StagedExecutable

New-Item -ItemType Directory -Path $OutputRoot -Force | Out-Null
$InstallerPath = Join-Path $OutputRoot `
    ("GameTranslator-{0}-windows-x64-{1}.exe" -f $ProductVersion, $Sku)
if (Test-Path -LiteralPath $InstallerPath) {
    throw "Refusing to overwrite an existing installer: $InstallerPath"
}
$IsccArguments = @(
    ("/DSourceRoot=" + $StagingRoot),
    ("/DOutputRoot=" + $OutputRoot),
    ("/DAppVersion=" + $ProductVersion),
    ("/DSku=" + $Sku),
    $InnoScript
)
if (-not $UnsignedContractBuild) {
    $InnoSignCommand = '$q' + $ResolvedSignTool + '$q sign /sha1 ' + `
        $SigningCertificateThumbprint + ' /fd SHA256 /td SHA256 /tr $q' + `
        $TimestampUrl + '$q $f'
    $IsccArguments = @(
        ("--signtool=phase18=" + $InnoSignCommand),
        "/DSignedBuild=1"
    ) + $IsccArguments
}
Invoke-Checked -Executable $Iscc -Arguments $IsccArguments
if (-not (Test-Path -LiteralPath $InstallerPath -PathType Leaf)) {
    throw "Inno Setup did not produce the expected installer: $InstallerPath"
}

if (-not $UnsignedContractBuild) {
    Invoke-Checked -Executable $ResolvedSignTool -Arguments @(
        "verify", "/pa", "/all", "/v", $InstallerPath
    )
}

$BuildClassification = if ($ReleaseBuild) { "Release" } else { "Contract" }
Write-Host "[phase18] $BuildClassification build created: $InstallerPath"
Write-Host "[phase18] Actual BASE/FULL_LOCAL Offline and Authenticode Gates remain NOT_EVALUATED."
