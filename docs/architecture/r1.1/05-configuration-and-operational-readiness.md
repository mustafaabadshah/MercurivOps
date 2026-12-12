# Configuration and operational readiness

MERCURIVOPS_PERSISTENCE_MODE accepts development, test and production. SQLite defaults to development for existing startup compatibility. PostgreSQL requires an explicit mode. Production requires an explicit PostgreSQL URL, matching Alembic revision, compatible application structure and initialized maintained checkpoint schema. Missing/unreachable storage or invalid configuration fails startup. /ready rechecks connectivity, revisions, checkpoint schema and the existing credential-vault dependency. /health remains compatible. Production runtime health omits the Python filesystem prefix.

Run python -m services.migrate_database before production startup. The existing Compose API now selects production mode. Supply credentials privately through MERCURIVOPS_DATABASE. Migration is a maintenance operation, with separate checkpoint setup and readiness verification. No URL or credential is included in unauthenticated responses.

## Local qualification environment

Official postgres:17.7-alpine, digest sha256:bb377b7239d2774ac8cc76f481596ce96c5a6b5e9d141f6d0a0ee371a6e7c0f2. Container mercurivops-r11-postgres is labeled mercurivops.phase=r1.1, binds 127.0.0.1:55432, uses a dedicated writable layer, 384 MiB, one CPU, 64 MiB shared buffers and 35 maximum connections. Observed idle memory was about 59 MiB. These are local settings, not a production capacity measurement.

Synthetic password storage uses Windows user-bound encryption in ignored local runtime state. scripts/r11-test-environment.ps1 decrypts it into process environment without printing it and selects test mode. Use that script only for this dedicated local container. The initial attempt to store the password in an artifact was rejected by automatic review and replaced before execution.

Restart with Docker API version 1.44 and docker start mercurivops-r11-postgres, wait for pg_isready, then dot-source scripts/r11-test-environment.ps1. The supported API override is scoped to the task process. Tests use separate temporary databases and remove them. Stop only this container after qualification. Preserve the official image and other projects' resources.

Repeat the locally qualified acceptance entry point from a standalone PowerShell under the Windows user who created the encrypted synthetic credential:

```powershell
Set-Location 'E:\MM Office\MercurivOps'
. ./scripts/r11-test-environment.ps1
docker start mercurivops-r11-postgres
try {
    $r11Ready = $false
    for ($r11Attempt = 0; $r11Attempt -lt 20; $r11Attempt++) {
        docker exec mercurivops-r11-postgres pg_isready -U mercurivops -d mercurivops_test
        if ($LASTEXITCODE -eq 0) { $r11Ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $r11Ready) { throw 'Dedicated PostgreSQL did not become ready.' }
    ./scripts/verify.ps1 -Mode acceptance -LogDir artifacts/r1.1/acceptance
} finally {
    docker stop mercurivops-r11-postgres
}
```

Acceptance refuses missing PostgreSQL/backup-container configuration, sets the default application database to the dedicated test service, and restores previous application mode/database settings in finally. CI supplies its own disposable URL and service-container ID. The helper credential is specific to this local container and Windows user; other machines must provision their own synthetic environment. Available RAM is advisory. Use one suite at a time.

The retained PostgreSQL image is about 266 MiB and the API image about 334 MiB by Docker image-size reporting. Shared layers affect actual disk use. The PostgreSQL limit is 384 MiB; its observed idle usage was about 59 MiB. No production sizing or performance target is established by these measurements.

No infrastructure vendor, region, paid service or production credential is selected. Connection scaling, production privileges, managed secret protection, operational alerting and restore drills remain later qualification.

Final cleanup observed zero temporary mvo_r11_ databases and stopped the owned container. The reusable PostgreSQL/API images and synthetic source database remain available for the documented restart procedure.
