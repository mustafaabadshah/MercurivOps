param(
  [ValidateSet("preflight", "focused", "security", "integration", "acceptance")]
  [string]$Mode = "preflight",
  [string]$Target = "",
  [string]$LogDir = "artifacts/verification",
  [string[]]$Targets = @(),
  [string[]]$Sources = @(),
  [ValidateRange(0, 100)] [int]$Durations = 20
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$py = ".\.venv-agent\Scripts\python.exe"

$watch = [Diagnostics.Stopwatch]::StartNew()
$runStamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssfff")
try {
  $os = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
  $freeGB = [math]::Round($os.FreePhysicalMemory / 1MB, 2)
  Write-Output "verify.ps1 ($Mode): available RAM $freeGB GiB (advisory; workloads sequential)."
} catch { Write-Output "verify.ps1 ($Mode): RAM measurement unavailable; workloads sequential." }

if ($Mode -eq "preflight") {
  $lintTargets = @(if ($Sources.Count) { $Sources } else { "foundation", "tests", "sdk", "cli", "lab", "services", "migrations" })
  & $py -m ruff check @lintTargets | Tee-Object -FilePath "$LogDir/preflight-$runStamp-ruff.log"
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  & $py -m py_compile server.py
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  node --check web/app.js
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  npm --prefix apps/web run check | Tee-Object -FilePath "$LogDir/preflight-$runStamp-tsc.log"
  exit $LASTEXITCODE
}

if ($Mode -in @("focused", "security")) {
  if (-not $Targets.Count -and [string]::IsNullOrWhiteSpace($Target)) {
    throw "Supply explicit -Target or -Targets for focused/security verification."
  }
  if ($Mode -eq "security" -and -not $env:MERCURIVOPS_TEST_POSTGRES) {
    throw "Security integration requires the existing disposable PostgreSQL test environment. Supply explicit PostgreSQL/security test targets."
  }
  $testTargets = @(if ($Targets.Count) { $Targets } else { $Target })
  $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssfff")
  $previousDatabase = [Environment]::GetEnvironmentVariable("MERCURIVOPS_DATABASE", "Process")
  $previousMode = [Environment]::GetEnvironmentVariable("MERCURIVOPS_PERSISTENCE_MODE", "Process")
  try {
    if ($Mode -eq "security") {
      $env:MERCURIVOPS_DATABASE = $env:MERCURIVOPS_TEST_POSTGRES
      $env:MERCURIVOPS_PERSISTENCE_MODE = "test"
    }
    & $py -m pytest @testTargets -q --tb=short "--durations=$Durations" --durations-min=0.5 "--junitxml=$LogDir/$Mode-$stamp.xml" | Tee-Object -FilePath "$LogDir/$Mode-$stamp.log"
    $result = $LASTEXITCODE
  } finally {
    [Environment]::SetEnvironmentVariable("MERCURIVOPS_DATABASE", $previousDatabase, "Process")
    [Environment]::SetEnvironmentVariable("MERCURIVOPS_PERSISTENCE_MODE", $previousMode, "Process")
  }
  @{ mode=$Mode; targets=$testTargets; exit_code=$result; elapsed_seconds=$watch.Elapsed.TotalSeconds } | ConvertTo-Json | Set-Content "$LogDir/$Mode-$stamp-summary.json"
  exit $result
}

if ($Mode -eq "integration") {
  npm --prefix apps/web run test:integration | Tee-Object -FilePath "$LogDir/integration-$runStamp.log"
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
    $stamp = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssfff")
    & $py -m pytest -q "--durations=$Durations" "--junitxml=$LogDir/acceptance-$stamp.xml" | Tee-Object -FilePath "$LogDir/acceptance-$stamp.log"
    exit $LASTEXITCODE
  } finally {
    [Environment]::SetEnvironmentVariable("MERCURIVOPS_DATABASE", $r11PreviousDatabase, "Process")
    [Environment]::SetEnvironmentVariable("MERCURIVOPS_PERSISTENCE_MODE", $r11PreviousMode, "Process")
  }
}
