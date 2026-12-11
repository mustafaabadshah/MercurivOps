from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

SAFE_MCP_CAPABILITIES = ("repository.read", "security.scan", "observability.read", "docs.read")


@dataclass(frozen=True)
class EcosystemAdapter:
    id: str
    name: str
    category: str
    milestone: str
    auth_strategy: str
    operations: tuple[str, ...]
    status: str = "contract_ready"


ECOSYSTEM_ADAPTERS = (
    EcosystemAdapter(
        id="gitlab",
        name="GitLab",
        category="source_control",
        milestone="M35",
        auth_strategy="OAuth2 / Project Access Token",
        operations=("repo.read", "mr.create", "pipeline.inspect"),
    ),
    EcosystemAdapter(
        id="bitbucket",
        name="Bitbucket",
        category="source_control",
        milestone="M35",
        auth_strategy="OAuth2 / App Password",
        operations=("repo.read", "pr.create", "pipeline.inspect"),
    ),
    EcosystemAdapter(
        id="jenkins",
        name="Jenkins",
        category="cicd",
        milestone="M36",
        auth_strategy="Scoped API Token + Crumb",
        operations=("job.inspect", "build.logs", "build.trigger"),
    ),
    EcosystemAdapter(
        id="kubernetes",
        name="Kubernetes (EKS / AKS / GKE)",
        category="orchestration",
        milestone="M37",
        auth_strategy="Short-lived OIDC Kubeconfig",
        operations=("workload.inspect", "rollout.status", "rollout.restart"),
    ),
    EcosystemAdapter(
        id="oidc_sso",
        name="Enterprise SAML / OIDC SSO",
        category="identity",
        milestone="M38",
        auth_strategy="OIDC Discovery / SAML 2.0",
        operations=("sso.login", "scim.sync", "group.role_map"),
    ),
)


def list_ecosystem_adapters():
    return [asdict(item) for item in ECOSYSTEM_ADAPTERS]


def validate_mcp_endpoint(endpoint: str) -> str:
    url = urlsplit(endpoint.strip())
    if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password:
        raise ValueError("MCP endpoint must be a valid HTTP(S) URL without embedded credentials.")
    return endpoint.strip()


def sanitize_mcp_capabilities(requested: list[str]) -> list[str]:
    """Enforce default-deny on untrusted MCP integrations: allow only safe read/scan capabilities."""
    filtered = [cap for cap in requested if cap in SAFE_MCP_CAPABILITIES]
    return filtered or ["repository.read"]
