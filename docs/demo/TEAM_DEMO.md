# Team demo: a small model, from request to running and watched

About 10 minutes. Project: `mercurivops-p3l-staging` (Iris, 150 rows).

## Before the demo (15 minutes early)

- Docker Desktop is running. Open the FreeLLMAPI desktop app.
- MercurivOps is open at http://127.0.0.1:3000 and you are signed in.
- Connectors → Connected → start MLflow, and Prometheus and Grafana.
- In the Iris chat, press **Run this version** → **Approve & run**, and wait until it says it is running.
- Close other heavy programs. This computer has little memory.

## The demo

| # | Say | Show |
|---|-----|------|
| 1 | "I ask for changes in plain words. Nothing happens until I approve." | MercurivOps chat with the Iris project. |
| 2 | "The model is a pipeline: prepare, train, check." | `dvc.yaml` on GitHub. In a terminal: `dvc dag` and `dvc metrics show`. |
| 3 | "A weak model cannot ship: the build fails below 90% accuracy." | `params.yaml` and `src/evaluate.py`. |
| 4 | "Every push is tested and the container is built." | GitHub → Actions → the latest green run. |
| 5 | "This failed this morning; MercurivOps made the fix and I approved it." | Pull request 25. |
| 6 | One small live change (below). | Plan → approve → exact lines → approve → pull request → Check test results. |
| 7 | "It runs as a container on this computer." | The app: `/predict?features=5.1,3.5,1.4,0.2` → setosa. |
| 8 | "We keep a record of each model." | MLflow: `iris`, accuracy 0.9737. |
| 9 | "And we watch it." | Grafana "Your apps": answering, response time, memory. |

### The live change

Type in the Iris project chat:

> In app.py, change the text the /version page returns from 2.0 to 3.0. Change nothing else. Make a plan so I can approve it.

Merge the pull request on GitHub yourself, then press **Run this version** again.

If the chat takes longer than two minutes, say the free AI model is slow and show pull request 25 instead.

## Terminal commands for step 2

```powershell
cd "$env:USERPROFILE\demo\iris"
```

```powershell
& "$env:USERPROFILE\tools\dvc\Scripts\dvc.exe" dag
```

```powershell
& "$env:USERPROFILE\tools\dvc\Scripts\dvc.exe" metrics show
```

## Be honest about

- "Deployed" means running on this computer after a click. It is not automatic cloud deployment.
- DVC lives in the project. MercurivOps does not run DVC itself, and it does not merge pull requests.
- The data comes from scikit-learn; there is no shared DVC storage.
- Terraform is set up for the CT scan app only, not this one.
- Do not ask MercurivOps to read a GitHub Actions log in a project chat: today it wrongly said GitHub was not connected.
