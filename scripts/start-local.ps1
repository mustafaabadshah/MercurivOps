# Start or stop MercurivOps on this computer, with its data in your user folder (see scripts/local_data.py).
param([switch]$Stop, [switch]$NoBrowser)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$web = Join-Path $root "apps\web"
$python = Join-Path $root ".venv-agent\Scripts\python.exe"
$dataTool = Join-Path $root "scripts\local_data.py"
$mercurivops = if ($env:MERCURIVOPS_HOME) { $env:MERCURIVOPS_HOME } else { Join-Path $HOME ".mercurivops" }
$data = Join-Path $mercurivops "data"
$logs = Join-Path $mercurivops "logs"
$pids = Join-Path $mercurivops "running.json"
$busy = Join-Path $mercurivops "updating.txt"

function Test-Port([int]$Port) {
    [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

if ($Stop) {
    if (-not (Test-Path $pids)) { "MercurivOps was not started by this script."; return }
    if ((Test-Path $busy) -and (Test-Port 8100)) {
        "Warning: $(Get-Content $busy) is being updated. Waiting up to 5 minutes, so it is not left half done."
        foreach ($try in 1..300) { if (-not (Test-Path $busy)) { break }; Start-Sleep -Seconds 1 }
        if (Test-Path $busy) { "Warning: the update did not finish. Check that app after the next start." }
    }
    foreach ($id in (Get-Content $pids -Raw | ConvertFrom-Json)) {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $id"
        # The number may belong to another program after a restart of the computer.
        if ($process -and $process.CommandLine -match "foundation\.app|next") { & taskkill /PID $id /T /F | Out-Null }
    }
    Remove-Item $pids
    # A web link needs MercurivOps to watch it, so it never stays open alone.
    if (Get-Command docker -ErrorAction SilentlyContinue) {
        try {
            $links = & docker ps --all --quiet --filter "name=^mercurivops-link-" 2>$null
            if ($links) { & docker rm --force $links 2>$null | Out-Null }
        } catch { "Docker did not answer, so an open web link could not be closed. It ends by itself." }
    }
    "MercurivOps is stopped. Apps you started in Docker keep running."
    return
}

if ((Test-Port 8100) -or (Test-Port 3000)) {
    "Something already uses port 8100 or 3000, probably MercurivOps itself. Open http://127.0.0.1:3000"
    if (-not $NoBrowser) { Start-Process "http://127.0.0.1:3000" }
    return
}

New-Item -ItemType Directory -Force $logs | Out-Null
& $python $dataTool prepare
if ($LASTEXITCODE) { throw "The data folder is not usable." }
& $python $dataTool backup
if ($LASTEXITCODE) { throw "The backup failed, so MercurivOps was not started." }

$env:MERCURIVOPS_DATABASE = "sqlite:///" + ((Join-Path $data "mercurivops.sqlite3") -replace "\\", "/")
$env:MERCURIVOPS_ENCRYPTION_KEY = (Get-Content (Join-Path $data "encryption.key") -Raw).Trim()
$env:MERCURIVOPS_WEB_ORIGIN = "http://127.0.0.1:3000"
$env:MERCURIVOPS_PUBLIC_API = "http://127.0.0.1:8100"
$env:MERCURIVOPS_PERSISTENCE_MODE = "development"
$env:PYTHONDONTWRITEBYTECODE = "1"
$settings = Join-Path $root ".env"
if (Test-Path $settings) {
    Get-Content $settings | ForEach-Object {
        if ($_ -match '^\s*(?:export\s+)?([A-Z0-9_]+)\s*=\s*(.*?)\s*$') {
            $name = $Matches[1]; $value = $Matches[2].Trim('"', "'")
            if (-not (Test-Path "env:$name")) { Set-Item "env:$name" $value }
        }
    }
}

# Rebuild the web pages only when the code changed.
$commit = (& git -C $root rev-parse HEAD)
$stamp = Join-Path $web ".next\mercurivops-commit"
if (-not (Test-Path $stamp) -or (Get-Content $stamp -Raw).Trim() -ne $commit) {
    "Building the web pages. This takes a minute or two."
    Push-Location $web
    try { & npm run build; if ($LASTEXITCODE) { throw "The web build failed." } } finally { Pop-Location }
    Set-Content -Path $stamp -Value $commit -Encoding ascii
}

# A restart used to empty the log that says why it was needed.
foreach ($name in "api", "web.err") {
    $log = Join-Path $logs "$name.log"
    if (Test-Path $log) { Move-Item -Force $log (Join-Path $logs "$name.previous.log") }
}
if (Test-Path $busy) { Remove-Item $busy }
$env:MERCURIVOPS_BUSY_FILE = $busy
$api = Start-Process $python -WorkingDirectory $root -WindowStyle Hidden -PassThru `
    -ArgumentList "-m uvicorn foundation.app:app --host 127.0.0.1 --port 8100 --no-access-log" `
    -RedirectStandardOutput (Join-Path $logs "api.out.log") -RedirectStandardError (Join-Path $logs "api.log")
$pages = Start-Process node -WorkingDirectory $web -WindowStyle Hidden -PassThru `
    -ArgumentList "node_modules/next/dist/bin/next start --hostname 127.0.0.1 -p 3000" `
    -RedirectStandardOutput (Join-Path $logs "web.log") -RedirectStandardError (Join-Path $logs "web.err.log")
ConvertTo-Json @($api.Id, $pages.Id) | Set-Content -Path $pids -Encoding ascii

foreach ($try in 1..90) {
    if ((Test-Port 8100) -and (Test-Port 3000)) { break }
    Start-Sleep -Seconds 1
}
if (-not ((Test-Port 8100) -and (Test-Port 3000))) { throw "MercurivOps did not start. See the logs in $logs" }
"MercurivOps is running at http://127.0.0.1:3000"
if (-not $NoBrowser) { Start-Process "http://127.0.0.1:3000" }
