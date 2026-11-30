param([int]$Port = 8000, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:PYTHONUTF8 = '1'
$env:RADAR_WORKER = '1'
$env:RADAR_DATA_DIR = Join-Path $PSScriptRoot 'data'
$localDatabase = Join-Path $PSScriptRoot 'recruit.db'
if (-not (Test-Path -LiteralPath $localDatabase)) {
    $localDatabase = Join-Path $env:RADAR_DATA_DIR 'recruit.db'
}
$env:DATABASE_URL = 'sqlite:///' + $localDatabase
$activeRuntime = Join-Path $PSScriptRoot 'data\active-runtime.json'
if (Test-Path -LiteralPath $activeRuntime) {
    $active = Get-Content -LiteralPath $activeRuntime -Raw | ConvertFrom-Json
    $runtimePath = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot $active.data_dir))
    $allowedRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot 'data')) + [IO.Path]::DirectorySeparatorChar
    if (-not $runtimePath.StartsWith($allowedRoot,[StringComparison]::OrdinalIgnoreCase) -or -not (Test-Path -LiteralPath (Join-Path $runtimePath 'recruit.db'))) { throw 'Invalid active runtime data directory' }
    if ($active.port -lt 1024 -or $active.port -gt 65535) { throw 'Invalid active runtime port' }
    if (-not $PSBoundParameters.ContainsKey('Port')) { $Port = [int]$active.port }
    $env:RADAR_DATA_DIR = $runtimePath
    $env:DATABASE_URL = 'sqlite:///' + (Join-Path $runtimePath 'recruit.db')
}
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
function Assert-InstallCapacity {
    $root = if ($env:RADAR_STORAGE_ROOT) { (Resolve-Path -LiteralPath $env:RADAR_STORAGE_ROOT).Path } else { $PSScriptRoot }
    if (-not $env:RADAR_STORAGE_ROOT) {
        $workspace = Split-Path -Parent $PSScriptRoot
        if (Test-Path -LiteralPath (Join-Path $workspace 'sites\recruit-radar-web\bridge') -PathType Container) {
            $root = $workspace
        }
    }
    $used = (Get-ChildItem -LiteralPath $root -File -Force -Recurse | Measure-Object -Property Length -Sum).Sum
    $drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($PSScriptRoot))
    $available = [Math]::Min(15000000000L - [long]$used, $drive.AvailableFreeSpace - 256000000L)
    if ($available -lt 1000000000L) {
        throw '설치 파일과 임시 파일을 위한 여유가 부족해 패키지 설치를 중단했습니다.'
    }
}
if (-not (Test-Path -LiteralPath $python)) {
    Assert-InstallCapacity
    $bootstrap = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($bootstrap) {
        & $bootstrap.Source -3 -m venv .venv
    } else {
        $bootstrap = Get-Command python.exe -ErrorAction SilentlyContinue
        if (-not $bootstrap) { throw 'Install Python 3.11 or newer before running this script.' }
        & $bootstrap.Source -m venv .venv
    }
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.11 이상이 필요합니다.' }
    & $python -m pip install --no-cache-dir -e '.[dev,analysis,documents]'
    if ($LASTEXITCODE -ne 0) { throw '패키지 설치 실패' }
}
& $python -c "import fastembed" 2>$null
if ($LASTEXITCODE -ne 0) {
    Assert-InstallCapacity
    & $python -m pip install --no-cache-dir -e '.[analysis]'
    if ($LASTEXITCODE -ne 0) { throw '유사도 분석 패키지 설치 실패' }
}
& $python -c "import pypdf, reportlab" 2>$null
if ($LASTEXITCODE -ne 0) {
    Assert-InstallCapacity
    & $python -m pip install --no-cache-dir -e '.[documents]'
    if ($LASTEXITCODE -ne 0) { throw '문서 분석/리포트 패키지 설치 실패' }
}
$alreadyRunning = $false
try {
    $health = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
    $definition = Invoke-RestMethod "http://127.0.0.1:$Port/openapi.json" -TimeoutSec 2
    $alreadyRunning = $health.ok -and $definition.info.title -eq 'Recruit Radar'
} catch {}
if ($alreadyRunning) {
    if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port" }
    Write-Host "Recruit Radar is already running at http://127.0.0.1:$Port/"
    exit 0
}
$launcherArgs = @('-X','utf8','-m','app.launcher','--port',$Port)
if (-not $NoBrowser) { $launcherArgs += '--open-browser' }
& $python @launcherArgs
exit $LASTEXITCODE
