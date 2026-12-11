param(
    [Parameter(Position = 0)]
    [ValidateSet("start", "status", "stop")]
    [string]$Action = "status",
    [int]$BackendPort = 8100,
    [int]$FrontendPort = 3000,
    [switch]$StartFrontend
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $Root ".venv-agent\Scripts\python.exe"
$PidFile = Join-Path $Root ".mercurivops-dev-pids.json"

function Get-ListeningProc {
    param([int]$Port)
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $conn) { return $null }
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $($conn.OwningProcess)" -ErrorAction SilentlyContinue
    return [pscustomobject]@{
        Pid        = $conn.OwningProcess
        Name       = $proc.Name
        Executable = $proc.ExecutablePath
    }
}

switch ($Action) {
    "status" {
        $backendProc = Get-ListeningProc -Port $BackendPort
        $frontendProc = Get-ListeningProc -Port $FrontendPort
        $readyInfo = $null
        try {
            $readyInfo = Invoke-RestMethod -Uri "http://127.0.0.1:$BackendPort/health/runtime" -TimeoutSec 2
        } catch {
            $readyInfo = $null
        }
        $dbProfile = if ($env:MERCURIVOPS_DATABASE) { "database URL configured" } else { "sqlite (phase1.sqlite3)" }
        [pscustomobject]@{
            backend_address     = "http://127.0.0.1:$BackendPort"
            backend_running     = [bool]$backendProc
            backend_pid         = if ($backendProc) { $backendProc.Pid } else { $null }
            backend_interpreter = if ($backendProc) { $backendProc.Executable } else { $null }
            uses_venv_agent     = if ($readyInfo -and $readyInfo.python_prefix) { $readyInfo.python_prefix -like "*\.venv-agent*" } elseif ($backendProc) { $backendProc.Executable -eq $VenvPython } else { $false }
            runtime_version     = if ($readyInfo) { $readyInfo.python_version } else { $null }
            agent_runtime       = if ($readyInfo) { $readyInfo.runtime_engine } else { "unreachable" }
            deepagents_ready    = if ($readyInfo) { [bool]$readyInfo.deepagents_available } else { $false }
            database_profile    = $dbProfile
            frontend_address    = "http://127.0.0.1:$FrontendPort"
            frontend_running    = [bool]$frontendProc
            frontend_pid        = if ($frontendProc) { $frontendProc.Pid } else { $null }
        } | Format-List
    }
    "start" {
        if (-not (Test-Path $VenvPython)) {
            throw "Missing .venv-agent interpreter at $VenvPython"
        }
        $existing = Get-ListeningProc -Port $BackendPort
        if ($existing) {
            Write-Host "Backend already listening on port $BackendPort (PID $($existing.Pid), $($existing.Executable))."
            exit 0
        }
        $keyFile = Join-Path $HOME ".mercurivops\encryption.key"
        if (-not $env:MERCURIVOPS_ENCRYPTION_KEY -and (Test-Path $keyFile)) {
            $env:MERCURIVOPS_ENCRYPTION_KEY = (Get-Content -Raw $keyFile).Trim()
        }
        $backend = Start-Process -FilePath $VenvPython -ArgumentList @(
            "-m", "uvicorn", "foundation.app:app", "--host", "127.0.0.1", "--port", "$BackendPort", "--no-access-log"
        ) -WorkingDirectory $Root -PassThru -WindowStyle Hidden

        $pids = @{ backend_pid = $backend.Id; frontend_pid = $null }
        if ($StartFrontend -and -not (Get-ListeningProc -Port $FrontendPort)) {
            $fe = Start-Process -FilePath "npm.cmd" -ArgumentList @("run", "dev") -WorkingDirectory (Join-Path $Root "apps\web") -PassThru -WindowStyle Hidden
            $pids.frontend_pid = $fe.Id
        }
        $pids | ConvertTo-Json | Set-Content -Encoding utf8 $PidFile
        $ready = $false
        for ($i = 0; $i -lt 15; $i++) {
            Start-Sleep -Seconds 1
            try {
                $r = Invoke-RestMethod -Uri "http://127.0.0.1:$BackendPort/ready" -TimeoutSec 2
                if ($r.status -eq "ready") { $ready = $true; break }
            } catch {}
        }
        Write-Host "Started MercurivOps backend (PID $($backend.Id)) using $VenvPython on http://127.0.0.1:$BackendPort (ready=$ready)"
    }
    "stop" {
        if (-not (Test-Path $PidFile)) {
            Write-Host "No script-managed PID file found ($PidFile). Leaving user processes untouched."
            exit 0
        }
        $pids = Get-Content -Raw $PidFile | ConvertFrom-Json
        foreach ($p in @($pids.backend_pid, $pids.frontend_pid)) {
            if ($p) {
                Stop-Process -Id $p -Force -ErrorAction SilentlyContinue
            }
        }
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped script-managed MercurivOps processes."
    }
}
