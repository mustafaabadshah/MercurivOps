# Iris flower app with Terraform (this computer only)

MercurivOps must have built the app once on this computer; Terraform runs that image.
Prometheus and Grafana are started from MercurivOps (Connectors, "Tools on this computer") and watch it.

Run these in this folder:

```powershell
& "$env:USERPROFILE\tools\terraform\terraform.exe" plan
```

```powershell
& "$env:USERPROFILE\tools\terraform\terraform.exe" apply
```

```powershell
& "$env:USERPROFILE\tools\terraform\terraform.exe" destroy
```

- Test: http://127.0.0.1:53000/predict?features=5.1,3.5,1.4,0.2
- Charts: http://127.0.0.1:3002/d/mercurivops-apps
- "Run this version" or "Stop" in MercurivOps changes the app outside Terraform. `apply` puts it back.
