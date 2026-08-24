[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$ServerPort = 18080,
    [switch]$SkipServerCheck
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$utf8Encoding = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $utf8Encoding
[Console]::OutputEncoding = $utf8Encoding
$OutputEncoding = $utf8Encoding

$projectRoot = $PSScriptRoot
$appPath = Join-Path $projectRoot ".venv\Scripts\game-translator.exe"
$modelAlias = "game-translator-rosetta-4b"
$healthUrl = "http://127.0.0.1:$ServerPort/health"
$modelsUrl = "http://127.0.0.1:$ServerPort/v1/models"

function Test-RosettaReady {
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        if ($health.status -ne "ok") {
            return $false
        }
        $models = Invoke-RestMethod -Uri $modelsUrl -TimeoutSec 2
        return @($models.data | ForEach-Object { $_.id }) -contains $modelAlias
    }
    catch {
        return $false
    }
}

function Get-GameTranslatorProcesses {
    return @(
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object {
                $_.Name -in @("game-translator.exe", "python.exe") -and
                $_.CommandLine -match $escapedAppPath
            }
    )
}

function Get-VisibleGameTranslatorProcess {
    param([object[]]$Processes)

    foreach ($candidate in $Processes) {
        $process = Get-Process -Id $candidate.ProcessId -ErrorAction SilentlyContinue
        if ($null -ne $process -and $process.MainWindowHandle -ne 0) {
            return $process
        }
    }
    return $null
}

if (-not (Test-Path -LiteralPath $appPath -PathType Leaf)) {
    Write-Error "프로젝트 실행 파일을 찾을 수 없습니다: $appPath"
    Write-Host "먼저 프로젝트 환경과 의존성을 설치해 주세요."
    exit 1
}

if (-not $SkipServerCheck -and -not (Test-RosettaReady)) {
    Write-Error "Rosetta 번역 서버가 준비되지 않았습니다."
    Write-Host "먼저 프로젝트 폴더에서 다음 스크립트를 실행해 주세요:"
    Write-Host "  .\start-rosetta-server.ps1" -ForegroundColor Yellow
    Write-Host "UI만 확인하려면 -SkipServerCheck 옵션을 사용할 수 있습니다."
    exit 1
}

$escapedAppPath = [regex]::Escape($appPath)
$running = @(Get-GameTranslatorProcesses)
$visibleProcess = Get-VisibleGameTranslatorProcess -Processes $running
if ($null -ne $visibleProcess) {
    Write-Host "Game Translator가 이미 실행 중입니다." -ForegroundColor Green
    Write-Host "프로세스 ID: $($visibleProcess.Id)"
    exit 0
}
if ($running.Count -gt 0) {
    Write-Host "창 없이 남은 이전 Game Translator 프로세스를 정리합니다..." -ForegroundColor Yellow
    $runningIds = @($running | ForEach-Object { [int]$_.ProcessId })
    Stop-Process -Id $runningIds -Force -ErrorAction Stop
    $cleanupDeadline = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $cleanupDeadline -and @(Get-GameTranslatorProcesses).Count -gt 0) {
        Start-Sleep -Milliseconds 100
    }
    if (@(Get-GameTranslatorProcesses).Count -gt 0) {
        Write-Error "이전 Game Translator 프로세스를 정리하지 못했습니다."
        exit 1
    }
}

Write-Host "Game Translator를 시작합니다..." -ForegroundColor Cyan
Start-Process -FilePath $appPath -WorkingDirectory $projectRoot
$startupDeadline = (Get-Date).AddSeconds(15)
$startedVisibleProcess = $null
while ((Get-Date) -lt $startupDeadline) {
    $startedVisibleProcess = Get-VisibleGameTranslatorProcess `
        -Processes @(Get-GameTranslatorProcesses)
    if ($null -ne $startedVisibleProcess) {
        break
    }
    Start-Sleep -Milliseconds 200
}

if ($null -eq $startedVisibleProcess) {
    Write-Error "15초 안에 Game Translator 창이 나타나지 않았습니다."
    exit 1
}

Write-Host "Game Translator가 실행되었습니다." -ForegroundColor Green
Write-Host "프로세스 ID: $($startedVisibleProcess.Id)"
