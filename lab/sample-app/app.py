import os

from fastapi import FastAPI

app = FastAPI(title="MercurivOps Lab Sample Service")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "lab-sample-app",
        "deployment_id": os.environ.get("MERCURIVOPS_DEPLOYMENT_ID", ""),
    }


@app.get("/ready")
def ready():
    return {"status": "ready"}
