param(
  [ValidateSet("preflight", "focused", "integration", "acceptance")]
  [string]$Mode = "preflight",
  [string]$Target = "tests/test_m53_container_engineering.py",
  [string]$LogDir = "artifacts/m53/logs"
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$py = ".\.venv-agent\Scripts\python.exe"

$os = Get-CimInstance Win32_OperatingSystem
$freeGB = [math]::Round($os.FreePhysicalMemory / 1MB, 2)
Write-Output "verify.ps1 ($Mode): available RAM $freeGB GiB (advisory; verification runs sequentially, no hard halt)."
if ($freeGB -lt 1) { Write-Output "verify.ps1: low available RAM - continuing sequentially; use smaller batches when a workload is impractical." }

if ($Mode -eq "preflight") {
  & $py -m ruff check foundation tests sdk cli lab services migrations | Tee-Object -FilePath "$LogDir/preflight_ruff.log"
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  & $py -m py_compile server.py
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  node --check web/app.js
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  npm --prefix apps/web run check | Tee-Object -FilePath "$LogDir/preflight_tsc.log"
  exit $LASTEXITCODE
}

if ($Mode -eq "focused") {
  & $py -m pytest $Target -x -q --tb=short | Tee-Object -FilePath "$LogDir/focused_pytest.log"
  exit $LASTEXITCODE
}

if ($Mode -eq "integration") {
  npm --prefix apps/web run test:integration | Tee-Object -FilePath "$LogDir/playwright_integration.log"
  exit $LASTEXITCODE
}

if ($Mode -eq "acceptance") {
  if (-not $env:MERCURIVOPS_TEST_POSTGRES -or -not $env:MERCURIVOPS_TEST_POSTGRES_CONTAINER) {
    throw "Acceptance requires a disposable PostgreSQL URL and its backup-tool container. Load scripts/r11-test-environment.ps1 or configure the CI service."
  }
  $r11PreviousDatabase = [Environment]::GetEnvironmentVariable("MERCURIVOPS_DATABASE", "Process")
  $r11PreviousMode = [Environment]::GetEnvironmentVariable("MERCURIVOPS_PERSISTENCE_MODE", "Process")
  try {
    $env:MERCURIVOPS_DATABASE = $env:MERCURIVOPS_TEST_POSTGRES
    $env:MERCURIVOPS_PERSISTENCE_MODE = "test"
    & $py -m pip check | Tee-Object -FilePath "$LogDir/acceptance_pip.log"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $py -m pytest -q --durations=15 | Tee-Object -FilePath "$LogDir/acceptance_pytest.log"
    exit $LASTEXITCODE
  } finally {
    [Environment]::SetEnvironmentVariable("MERCURIVOPS_DATABASE", $r11PreviousDatabase, "Process")
    [Environment]::SetEnvironmentVariable("MERCURIVOPS_PERSISTENCE_MODE", $r11PreviousMode, "Process")
  }
}
