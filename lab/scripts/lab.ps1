param(
    [ValidateSet("preflight", "up", "status", "verify", "down")]
    [string]$Action = "preflight"
)

$composeFile = Join-Path $PSScriptRoot "..\compose.lab.yml"

if ($Action -eq "preflight") {
    $os = Get-CimInstance Win32_OperatingSystem
    $freeGB = [math]::Round($os.FreePhysicalMemory / 1MB, 2)
    Write-Output "Free RAM: $freeGB GB"
    foreach ($cmd in "docker", "kubectl", "kind", "k3d", "tofu") {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        Write-Output "$cmd`: $(if ($found) { $found.Source } else { 'NOT INSTALLED' })"
    }
    docker info --format "Docker Server: {{.ServerVersion}}" 2>&1
} elseif ($Action -eq "up") {
    docker compose -f $composeFile up -d --build
} elseif ($Action -eq "down") {
    docker compose -f $composeFile down --volumes
} elseif ($Action -eq "verify") {
    docker compose -f $composeFile ps
    python -c "import httpx; r = httpx.get('http://127.0.0.1:8080/health', timeout=3); print('sample-app:', r.status_code, r.text)"
} else {
    docker compose -f $composeFile ps
}
