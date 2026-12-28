# CT scan app and Prometheus with Terraform (this computer only)

Terraform keeps the CT scan app and Prometheus running with the same settings each time.
MercurivOps must have built the app once on this computer; Terraform runs that image.

Terraform is at `%USERPROFILE%\tools\terraform\terraform.exe`. Run these in this folder:

```powershell
& "$env:USERPROFILE\tools\terraform\terraform.exe" plan
```

```powershell
& "$env:USERPROFILE\tools\terraform\terraform.exe" apply
```

```powershell
& "$env:USERPROFILE\tools\terraform\terraform.exe" destroy
```

- App: http://127.0.0.1:57820 (about 5 minutes to start). Prometheus: http://127.0.0.1:9090.
- After a new version is built, set `app_commit` in `main.tf`.
- "Run this version" or "Stop" in MercurivOps changes the app outside Terraform. `apply` puts it back.
- The plugin `kreuzwerker/docker` is maintained by its community, not by Docker or HashiCorp.
- The state file stays in this folder and is not committed.
