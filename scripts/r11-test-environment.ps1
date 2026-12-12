# Load only the encrypted synthetic secret for the dedicated local R1.1 container.
$r11Root = Split-Path -Parent $PSScriptRoot
$r11SecretPath = Join-Path $r11Root '.mercurivops-local-vault-r11-secret'
$r11SecurePassword = Get-Content -LiteralPath $r11SecretPath -Raw | ConvertTo-SecureString
$r11Credential = [System.Net.NetworkCredential]::new('', $r11SecurePassword)
$env:MERCURIVOPS_TEST_POSTGRES = 'postgresql+psycopg://mercurivops:' + $r11Credential.Password + '@127.0.0.1:55432/mercurivops_test'
$env:DOCKER_API_VERSION = '1.44'
$env:MERCURIVOPS_PERSISTENCE_MODE = 'test'
$env:MERCURIVOPS_TEST_POSTGRES_CONTAINER = 'mercurivops-r11-postgres'
