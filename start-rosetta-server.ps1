[CmdletBinding()]
param(
    [string]$Distribution = "Ubuntu",
    [ValidateRange(0, 64)]
    [int]$CudaDevice = 1,
    [ValidateRange(1, 65535)]
    [int]$Port = 18080,
    [ValidateRange(10, 600)]
    [int]$ReadyTimeoutSeconds = 120
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$utf8Encoding = [System.Text.UTF8Encoding]::new($false)
[Console]::InputEncoding = $utf8Encoding
[Console]::OutputEncoding = $utf8Encoding
$OutputEncoding = $utf8Encoding

$projectRoot = $PSScriptRoot
$serverPath = "/usr/local/bin/llama-server"
$modelPath = "/models/game-translator-candidates/rosetta/Q5_K_M/YanoljaNEXT-Rosetta-4B-2511-bf16-q5_k_m.gguf"
$modelAlias = "game-translator-rosetta-4b"
$templateWindowsPath = Join-Path $projectRoot "src\game_translator\infrastructure\ai\templates\rosetta_chat.jinja"
$healthUrl = "http://127.0.0.1:$Port/health"
$modelsUrl = "http://127.0.0.1:$Port/v1/models"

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

function Convert-WindowsPathToWslPath {
    param([Parameter(Mandatory)][string]$WindowsPath)

    $absolutePath = [System.IO.Path]::GetFullPath($WindowsPath)
    if ($absolutePath -notmatch '^(?<drive>[A-Za-z]):\\(?<rest>.+)$') {
        throw "WSL path conversion requires a local Windows drive path: $absolutePath"
    }
    $drive = $Matches.drive.ToLowerInvariant()
    $rest = $Matches.rest -replace '\\', '/'
    return "/mnt/$drive/$rest"
}

if (Test-RosettaReady) {
    Write-Host "Rosetta 번역 서버가 이미 준비되어 있습니다." -ForegroundColor Green
    Write-Host "주소: http://127.0.0.1:$Port"
    exit 0
}

$portOccupied = Test-NetConnection -ComputerName 127.0.0.1 -Port $Port `
    -InformationLevel Quiet -WarningAction SilentlyContinue
if ($portOccupied) {
    Write-Error "포트 $Port 을 다른 프로세스가 사용 중이거나 서버가 아직 준비되지 않았습니다. 잠시 후 다시 실행해 주세요."
    exit 1
}

if (-not (Test-Path -LiteralPath $templateWindowsPath -PathType Leaf)) {
    Write-Error "Rosetta 템플릿을 찾을 수 없습니다: $templateWindowsPath"
    exit 1
}

& wsl.exe -d $Distribution -- /bin/true 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Error "WSL 배포판 '$Distribution'을 사용할 수 없습니다. Ubuntu가 실행 가능한지 확인해 주세요."
    exit 1
}

try {
    $templateWslPath = Convert-WindowsPathToWslPath -WindowsPath $templateWindowsPath
}
catch {
    Write-Error "프로젝트 경로를 WSL 경로로 변환하지 못했습니다: $($_.Exception.Message)"
    exit 1
}

& wsl.exe -d $Distribution -- test -x $serverPath
if ($LASTEXITCODE -ne 0) {
    Write-Error "WSL에서 llama-server를 찾을 수 없습니다: $serverPath"
    exit 1
}
& wsl.exe -d $Distribution -- test -f $modelPath
if ($LASTEXITCODE -ne 0) {
    Write-Error "WSL에서 Rosetta 모델을 찾을 수 없습니다: $modelPath"
    exit 1
}
& wsl.exe -d $Distribution -- test -f $templateWslPath
if ($LASTEXITCODE -ne 0) {
    Write-Error "WSL에서 Rosetta 템플릿을 읽을 수 없습니다: $templateWslPath"
    exit 1
}

$serverArguments = @(
    "-d", $Distribution,
    "--",
    "env", "CUDA_VISIBLE_DEVICES=$CudaDevice",
    $serverPath,
    "--model", $modelPath,
    "--alias", $modelAlias,
    "--host", "127.0.0.1",
    "--port", "$Port",
    "--ctx-size", "2048",
    "--parallel", "1",
    "--gpu-layers", "99",
    "--flash-attn", "on",
    "--jinja",
    "--chat-template-file", $templateWslPath,
    "--reasoning", "off",
    "--no-webui"
)

Write-Host "Rosetta 번역 서버를 시작합니다..." -ForegroundColor Cyan
Write-Host "GPU: CUDA 장치 $CudaDevice / 포트: $Port"
$serverProcess = Start-Process -FilePath "wsl.exe" -ArgumentList $serverArguments `
    -NoNewWindow -PassThru

$deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
$ready = $false
try {
    while ((Get-Date) -lt $deadline) {
        if ($serverProcess.HasExited) {
            Write-Error "llama-server가 준비되기 전에 종료되었습니다. 종료 코드: $($serverProcess.ExitCode)"
            exit 1
        }
        if (Test-RosettaReady) {
            $ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }

    if (-not $ready) {
        Write-Error "$ReadyTimeoutSeconds 초 안에 Rosetta 서버가 준비되지 않았습니다."
        exit 1
    }

    Write-Host "Rosetta 번역 서버가 준비되었습니다." -ForegroundColor Green
    Write-Host "이 창을 열어 두세요. 종료하려면 Ctrl+C를 누르세요."
    Wait-Process -Id $serverProcess.Id
}
finally {
    if (-not $serverProcess.HasExited) {
        Stop-Process -Id $serverProcess.Id -Force -ErrorAction SilentlyContinue
    }
}
