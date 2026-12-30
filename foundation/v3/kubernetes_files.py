"""The files that put one web app on Kubernetes: a Helm chart and a workflow that publishes its image.

Made from fixed templates, with no model. Nothing here talks to a cluster.
"""
import re

from foundation.v3.helm_engineering import generate_chart

_EXPOSE = re.compile(r"^\s*EXPOSE\s+(\d{2,5})", re.MULTILINE | re.IGNORECASE)

_DEPLOYMENT = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ .Release.Name }}
spec:
  replicas: {{ .Values.replicaCount }}
  selector:
    matchLabels:
      app: {{ .Release.Name }}
  template:
    metadata:
      labels:
        app: {{ .Release.Name }}
    spec:
      automountServiceAccountToken: false
      containers:
        - name: app
          image: "{{ .Values.image.repository }}:{{ .Values.image.tag }}"
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: [ALL]
          ports:
            - containerPort: {{ .Values.service.port }}
          readinessProbe:
            tcpSocket:
              port: {{ .Values.service.port }}
            periodSeconds: 10
          resources:
            {{- toYaml .Values.resources | nindent 12 }}
"""

_SERVICE = """apiVersion: v1
kind: Service
metadata:
  name: {{ .Release.Name }}
spec:
  type: {{ .Values.service.type | default "ClusterIP" }}
  selector:
    app: {{ .Release.Name }}
  ports:
    - port: {{ .Values.service.port }}
      targetPort: {{ .Values.service.port }}
      {{- if .Values.service.nodePort }}
      nodePort: {{ .Values.service.nodePort }}
      {{- end }}
"""

_PUBLISH = """name: Publish image
on:
  push:
    branches: [BRANCH]
  workflow_dispatch:
permissions:
  contents: read
  packages: write
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: docker/login-action@v3
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}
      - uses: docker/build-push-action@v6
        with:
          context: .
          push: true
          tags: |
            IMAGE:latest
            IMAGE:${{ github.sha }}
"""


def chart_name(repository: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", repository.rsplit("/", 1)[-1].lower()).strip("-")[:53].strip("-") or "app"


def kubernetes_files(repository: str, branch: str, dockerfile: str | None) -> dict[str, str]:
    if dockerfile is None:
        raise ValueError("This project has no Dockerfile. Ask in chat to add one first.")
    found = _EXPOSE.search(dockerfile)
    if not found:
        raise ValueError("The Dockerfile does not say which port the app uses. Ask in chat to add an EXPOSE line first.")
    if not re.fullmatch(r"[A-Za-z0-9._/-]+", branch):
        raise ValueError("This branch name cannot be used in a workflow.")
    name, port, image = chart_name(repository), int(found[1]), f"ghcr.io/{repository.lower()}"
    generate_chart({"name": name, "port": port, "image": image})
    root = f"deploy/helm/{name}"
    return {
        f"{root}/Chart.yaml": f"apiVersion: v2\nname: {name}\ndescription: {name} web app\nversion: 0.1.0\n",
        f"{root}/values.yaml": (f"replicaCount: 1\nimage:\n  repository: {image}\n  tag: latest\n"
                                f"service:\n  port: {port}\nresources:\n  requests:\n    memory: 256Mi\n"
                                "  limits:\n    memory: 2Gi\n"),
        f"{root}/templates/deployment.yaml": _DEPLOYMENT,
        f"{root}/templates/service.yaml": _SERVICE,
        ".github/workflows/publish-image.yml": _PUBLISH.replace("BRANCH", branch).replace("IMAGE", image),
    }
