"""Flagship 3 execution helper: generate container/K8s/CI manifests and validate via local Docker CLI.

Invariants:
- Never executes `docker push`, `kubectl apply`, or arbitrary shell commands.
- Always uses `shell=False` with strict argument lists and bounded timeouts.
- Always returns a deterministic SHA-256 `receipt_digest`.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any


def generate_flagship3_bundle(app_name: str, *, port: int = 8000) -> dict[str, str]:
    """Return minimal, non-root, production-oriented Dockerfile, Compose, K8s, and CI manifests."""
    safe_name = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in (app_name or "app").lower()).strip("-") or "app"
    dockerfile = (
        "FROM python:3.12-slim AS builder\n"
        "WORKDIR /app\n"
        "COPY requirements.txt .\n"
        "RUN pip install --no-cache-dir --prefix=/install -r requirements.txt\n\n"
        "FROM python:3.12-slim\n"
        "WORKDIR /app\n"
        "RUN useradd --create-home --shell /bin/bash appuser\n"
        "COPY --from=builder /install /usr/local\n"
        "COPY . .\n"
        "USER appuser\n"
        f"EXPOSE {port}\n"
        f'CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "{port}"]\n'
    )
    compose = (
        "services:\n"
        f"  {safe_name}:\n"
        "    build: .\n"
        f'    ports:\n      - "{port}:{port}"\n'
        "    env_file:\n"
        "      - path: .env\n"
        "        required: false\n"
        "    restart: unless-stopped\n"
    )
    k8s_deploy = (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        f"  name: {safe_name}\n"
        "spec:\n"
        "  replicas: 2\n"
        "  selector:\n"
        "    matchLabels:\n"
        f"      app: {safe_name}\n"
        "  template:\n"
        "    metadata:\n"
        "      labels:\n"
        f"        app: {safe_name}\n"
        "    spec:\n"
        "      containers:\n"
        f"        - name: {safe_name}\n"
        f"          image: {safe_name}:local\n"
        "          ports:\n"
        f"            - containerPort: {port}\n"
        "          readinessProbe:\n"
        "            httpGet:\n"
        "              path: /health\n"
        f"              port: {port}\n"
        "          securityContext:\n"
        "            runAsNonRoot: true\n"
        "            allowPrivilegeEscalation: false\n"
    )
    k8s_service = (
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata:\n"
        f"  name: {safe_name}\n"
        "spec:\n"
        "  selector:\n"
        f"    app: {safe_name}\n"
        "  ports:\n"
        f"    - port: 80\n      targetPort: {port}\n"
    )
    ci_workflow = (
        "name: Flagship CI\n"
        "on:\n  push:\n    branches: [main]\n  pull_request:\n\n"
        "jobs:\n"
        "  validate:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - name: Validate Compose\n"
        "        run: docker compose config --quiet\n"
        "      - name: Build Container Image\n"
        f"        run: docker build -t {safe_name}:ci .\n"
    )
    return {
        "Dockerfile": dockerfile,
        "docker-compose.yml": compose,
        "k8s/deployment.yaml": k8s_deploy,
        "k8s/service.yaml": k8s_service,
        ".github/workflows/ci.yml": ci_workflow,
    }


def validate_compose_with_local_docker(
    canonical_root: str | Path,
    *,
    plan_id: str,
    plan_digest: str,
    timeout_sec: int = 15,
) -> dict[str, Any]:
    """Run read-only `docker compose config --quiet` inside an approved directory root."""
    root = Path(canonical_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Directory root does not exist: {root}")
    docker_bin = shutil.which("docker")
    compose_file = next(
        (root / name for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml") if (root / name).is_file()),
        None,
    )
    if compose_file is None:
        result: dict[str, Any] = {
            "status": "gap",
            "exit_code": None,
            "detail": "No compose file found.",
        }
    elif docker_bin is None:
        result = {
            "status": "not_run",
            "exit_code": None,
            "detail": "docker CLI not available on PATH.",
        }
    else:
        proc = subprocess.run(
            [docker_bin, "compose", "-f", str(compose_file), "config", "--quiet"],
            cwd=str(root),
            capture_output=True,
            text=True,
            shell=False,
            timeout=timeout_sec,
        )
        result = {
            "status": "pass" if proc.returncode == 0 else "fail",
            "exit_code": proc.returncode,
            "compose_file": compose_file.name,
            "detail": "docker compose config --quiet passed." if proc.returncode == 0 else (proc.stderr.strip()[:400] or "Compose validation failed."),
        }

    body: dict[str, Any] = {
        "plan_id": plan_id.strip(),
        "plan_digest": plan_digest.strip(),
        "canonical_root": str(root),
        "read_only": True,
        "validation": result,
        "executed_at": int(time.time()),
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body["receipt_digest"] = hashlib.sha256(raw).hexdigest()
    return body


def persist_and_validate_flagship3(
    target_dir: str | Path,
    *,
    app_name: str,
    plan_id: str,
    plan_digest: str,
    port: int = 8000,
    run_docker_build: bool = False,
    timeout_sec: int = 60,
) -> dict[str, Any]:
    """Persist Flagship 3 manifests into an isolated directory and run local Docker checks if available.

    Never executes `docker push` or remote cluster applies. When the Docker daemon is not running,
    reports `daemon_unavailable` honestly instead of failing the workflow state unexpectedly.
    """
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    bundle = generate_flagship3_bundle(app_name, port=port)
    written_files: list[str] = []
    for rel, content in bundle.items():
        dest = (root / rel).resolve()
        if not str(dest).startswith(str(root)):
            raise ValueError(f"Unsafe manifest path: {rel}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        written_files.append(rel)

    compose_receipt = validate_compose_with_local_docker(
        root,
        plan_id=plan_id,
        plan_digest=plan_digest,
        timeout_sec=min(timeout_sec, 15),
    )
    build_result: dict[str, Any] = {"status": "not_requested", "exit_code": None, "log_tail": ""}
    if run_docker_build:
        docker_bin = shutil.which("docker")
        if docker_bin is None:
            build_result = {"status": "not_run", "exit_code": None, "log_tail": "docker CLI not available on PATH."}
        else:
            info = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                shell=False,
                timeout=10,
            )
            if info.returncode != 0 or not info.stdout.strip():
                build_result = {
                    "status": "daemon_unavailable",
                    "exit_code": info.returncode,
                    "log_tail": "Docker Desktop / daemon is not running locally; start Docker to execute image build.",
                }
            else:
                safe_tag = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in app_name.lower()).strip("-") or "app"
                proc = subprocess.run(
                    [docker_bin, "build", "-t", f"{safe_tag}:local", "."],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=timeout_sec,
                )
                combined = (proc.stdout + "\n" + proc.stderr).strip()
                build_result = {
                    "status": "pass" if proc.returncode == 0 else "fail",
                    "exit_code": proc.returncode,
                    "image_tag": f"{safe_tag}:local",
                    "log_tail": combined[-1200:],
                }

    body: dict[str, Any] = {
        "plan_id": plan_id.strip(),
        "plan_digest": plan_digest.strip(),
        "target_dir": str(root),
        "written_files": sorted(written_files),
        "compose_validation": compose_receipt["validation"],
        "docker_build": build_result,
        "executed_at": int(time.time()),
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body["receipt_digest"] = hashlib.sha256(raw).hexdigest()
    return body
