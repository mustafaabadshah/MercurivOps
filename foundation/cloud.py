from dataclasses import dataclass


@dataclass(frozen=True)
class CloudTarget:
    id: str
    label: str
    managed_container_service: str
    federated_auth: str
    default_region: str
    identity_hint: str


CLOUD_TARGETS = {
    "aws": CloudTarget(
        id="aws",
        label="Amazon Web Services",
        managed_container_service="ECS / Fargate",
        federated_auth="AWS STS OIDC Role Assumption",
        default_region="us-east-1",
        identity_hint="arn:aws:iam::123456789012:role/mercurivops-deploy",
    ),
    "azure": CloudTarget(
        id="azure",
        label="Microsoft Azure",
        managed_container_service="Azure Container Apps",
        federated_auth="Microsoft Entra Workload Identity Federation",
        default_region="eastus",
        identity_hint="tenant-id/client-id/subscription-id",
    ),
    "gcp": CloudTarget(
        id="gcp",
        label="Google Cloud",
        managed_container_service="Cloud Run",
        federated_auth="GCP Workload Identity Federation",
        default_region="us-central1",
        identity_hint="projects/123456/locations/global/workloadIdentityPools/mercurivops",
    ),
}


def generate_opentofu(provider: str, service_name: str, region: str, image: str, environment: str) -> str:
    """Generate a starter OpenTofu/Terraform configuration for managed containers."""
    safe_name = "".join(c if c.isalnum() or c == "-" else "-" for c in service_name.lower()).strip("-") or "app"
    if provider == "aws":
        return f'''terraform {{
  required_providers {{
    aws = {{ source = "hashicorp/aws", version = "~> 5.0" }}
  }}
}}

provider "aws" {{
  region = "{region}"
}}

resource "aws_ecs_cluster" "{safe_name}" {{
  name = "{safe_name}-{environment}"
}}

resource "aws_ecs_task_definition" "{safe_name}" {{
  family                   = "{safe_name}-{environment}"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = "256"
  memory                   = "512"
  container_definitions = jsonencode([{{
    name      = "{safe_name}"
    image     = "{image}"
    essential = true
    portMappings = [{{ containerPort = 8000, protocol = "tcp" }}]
  }}])
}}
'''
    if provider == "azure":
        return f'''terraform {{
  required_providers {{
    azurerm = {{ source = "hashicorp/azurerm", version = "~> 4.0" }}
  }}
}}

provider "azurerm" {{
  features {{}}
}}

resource "azurerm_container_app" "{safe_name}" {{
  name                         = "{safe_name}-{environment}"
  resource_group_name          = "rg-{safe_name}-{environment}"
  container_app_environment_id = var.container_app_env_id
  revision_mode                = "Single"
  template {{
    container {{
      name   = "{safe_name}"
      image  = "{image}"
      cpu    = 0.25
      memory = "0.5Gi"
    }}
  }}
}}
'''
    return f'''terraform {{
  required_providers {{
    google = {{ source = "hashicorp/google", version = "~> 6.0" }}
  }}
}}

provider "google" {{
  project = var.project_id
  region  = "{region}"
}}

resource "google_cloud_run_v2_service" "{safe_name}" {{
  name     = "{safe_name}-{environment}"
  location = "{region}"
  template {{
    containers {{
      image = "{image}"
    }}
  }}
}}
'''


def propose_remediation(source: str, severity: str, title: str) -> str:
    """Return a policy-bounded remediation proposal (never auto-deletes production resources)."""
    low = title.lower()
    if "database" in low or severity == "CRITICAL":
        return "Escalate to workspace owner; inspect logs and backups before any state mutation."
    if source == "ci_failure":
        return "Inspect failing workflow logs, validate fix in isolated sandbox, and open a PR for approval."
    if source == "deployment_health":
        return "Run health verification; if failing, execute an owner-approved rollback to previous known-good artifact."
    return "Record diagnostic evidence and draft a bounded remediation plan for owner review."


def generate_k8s_gitops(service_name: str, image: str, environment: str = "staging", replicas: int = 2) -> dict[str, str]:
    """Generate GitOps-first Kubernetes manifests and Argo CD Application YAML."""
    safe = "".join(c if c.isalnum() or c == "-" else "-" for c in service_name.lower()).strip("-") or "app"
    deployment_yaml = f"""apiVersion: apps/v1
kind: Deployment
metadata:
  name: {safe}
  namespace: {environment}
spec:
  replicas: {replicas}
  selector:
    matchLabels:
      app: {safe}
  template:
    metadata:
      labels:
        app: {safe}
    spec:
      securityContext:
        runAsNonRoot: true
      containers:
        - name: {safe}
          image: {image}
          ports:
            - containerPort: 8000
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
"""
    argocd_yaml = f"""apiVersion: argoproj.io/v1alpha1
kind: Application
metadata:
  name: {safe}-{environment}
  namespace: argocd
spec:
  project: default
  source:
    repoURL: https://github.com/org/{safe}
    targetRevision: HEAD
    path: deploy/k8s/{environment}
  destination:
    server: https://kubernetes.default.svc
    namespace: {environment}
  syncPolicy:
    automated:
      prune: true
      selfHeal: true
"""
    return {
        f"deploy/k8s/{environment}/deployment.yaml": deployment_yaml,
        f"deploy/gitops/{safe}-{environment}.yaml": argocd_yaml,
    }
