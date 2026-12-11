"""Canonical versioned tool catalogue, project requirement intelligence, and installation strategy planner (M54)."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation.v3.capability_registry import CapabilityManifest

InstallStrategyKind = Literal[
    "REUSE_EXISTING",
    "PROJECT_VENV",
    "PORTABLE_BINARY",
    "WINGET",
    "OFFICIAL_INSTALLER",
    "ADMIN_RESTRICTED",
    "UNSUPPORTED",
]

ToolReadinessStatus = Literal[
    "SATISFIED",
    "COMPATIBLE",
    "MISSING",
    "INCOMPATIBLE",
    "ENGINE_UNAVAILABLE",
    "UNSUPPORTED_PLATFORM",
]


class ToolRecipe(BaseModel):
    method: InstallStrategyKind
    package_id_or_url: str
    scope: Literal["project_local", "user_tools_dir", "user_profile", "machine_admin"]
    privileges: Literal["none", "user", "admin"] = "user"
    provenance_mechanism: str
    supported: bool = True
    notes: str = ""


class ToolCatalogueEntry(BaseModel):
    tool_id: str
    family: str
    publisher: str
    official_source: str
    supported_platforms: list[str]
    supported_architectures: list[str] = Field(default_factory=lambda: ["AMD64", "x86_64", "arm64"])
    version_probe_args: list[str]
    min_recommended_version: str | None = None
    license: str
    required_privileges: Literal["user", "admin"] = "user"
    recipes: list[ToolRecipe] = Field(default_factory=list)
    maturity: Literal["T1", "T4", "T5"] = "T4"
    security_restrictions: list[str] = Field(default_factory=list)


class ProjectToolRequirement(BaseModel):
    tool_id: str
    necessity: Literal["required", "recommended", "optional"]
    source_evidence: str
    min_version: str | None = None


class EnvironmentToolAssessment(BaseModel):
    tool_id: str
    necessity: Literal["required", "recommended", "optional"]
    status: ToolReadinessStatus
    installed_version: str | None = None
    recommended_strategy: InstallStrategyKind
    requires_elevation: bool = False
    reason: str


CANONICAL_TOOL_CATALOGUE: dict[str, ToolCatalogueEntry] = {
    "git": ToolCatalogueEntry(
        tool_id="git",
        family="vcs",
        publisher="Git for Windows / Software Freedom Conservancy",
        official_source="https://git-scm.com/downloads",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["--version"],
        min_recommended_version="2.40.0",
        license="GPL-2.0",
        recipes=[
            ToolRecipe(
                method="WINGET",
                package_id_or_url="Git.Git",
                scope="user_profile",
                privileges="user",
                provenance_mechanism="winget_manifest_sha256",
            )
        ],
    ),
    "python": ToolCatalogueEntry(
        tool_id="python",
        family="runtime",
        publisher="Python Software Foundation",
        official_source="https://www.python.org/downloads/",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["--version"],
        min_recommended_version="3.11.0",
        license="PSF-2.0",
        recipes=[
            ToolRecipe(
                method="PROJECT_VENV",
                package_id_or_url="python-venv",
                scope="project_local",
                privileges="user",
                provenance_mechanism="local_python_stdlib_venv",
            ),
            ToolRecipe(
                method="WINGET",
                package_id_or_url="Python.Python.3.12",
                scope="user_profile",
                privileges="user",
                provenance_mechanism="winget_manifest_sha256",
            ),
        ],
    ),
    "node": ToolCatalogueEntry(
        tool_id="node",
        family="runtime",
        publisher="OpenJS Foundation",
        official_source="https://nodejs.org/en/download",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["--version"],
        min_recommended_version="20.0.0",
        license="MIT",
        recipes=[
            ToolRecipe(
                method="WINGET",
                package_id_or_url="OpenJS.NodeJS.LTS",
                scope="user_profile",
                privileges="user",
                provenance_mechanism="winget_manifest_sha256",
            )
        ],
    ),
    "docker": ToolCatalogueEntry(
        tool_id="docker",
        family="container",
        publisher="Docker Inc.",
        official_source="https://docs.docker.com/desktop/install/windows-install/",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["--version"],
        license="Apache-2.0 / Docker Subscription",
        required_privileges="admin",
        recipes=[
            ToolRecipe(
                method="ADMIN_RESTRICTED",
                package_id_or_url="Docker.DockerDesktop",
                scope="machine_admin",
                privileges="admin",
                provenance_mechanism="official_vendor_installer",
                supported=False,
                notes="Docker Desktop requires administrator elevation and WSL2/Hyper-V; never auto-installed.",
            )
        ],
        maturity="T1",
        security_restrictions=["Requires separate administrator consent; blocked in user-scoped automation."],
    ),
    "opentofu": ToolCatalogueEntry(
        tool_id="opentofu",
        family="iac",
        publisher="OpenTofu / Linux Foundation",
        official_source="https://github.com/opentofu/opentofu/releases",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["version"],
        min_recommended_version="1.8.0",
        license="MPL-2.0",
        recipes=[
            ToolRecipe(
                method="PORTABLE_BINARY",
                package_id_or_url="https://github.com/opentofu/opentofu/releases/download/v1.8.8/tofu_1.8.8_windows_amd64.zip",
                scope="user_tools_dir",
                privileges="user",
                provenance_mechanism="official_release_sha256_and_cosign",
            ),
            ToolRecipe(
                method="WINGET",
                package_id_or_url="OpenTofu.Tofu",
                scope="user_profile",
                privileges="user",
                provenance_mechanism="winget_manifest_sha256",
            ),
        ],
    ),
    "kubectl": ToolCatalogueEntry(
        tool_id="kubectl",
        family="kubernetes",
        publisher="Kubernetes / CNCF",
        official_source="https://kubernetes.io/docs/tasks/tools/",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["version", "--client", "--output=yaml"],
        min_recommended_version="1.30.0",
        license="Apache-2.0",
        recipes=[
            ToolRecipe(
                method="PORTABLE_BINARY",
                package_id_or_url="https://dl.k8s.io/release/v1.31.2/bin/windows/amd64/kubectl.exe",
                scope="user_tools_dir",
                privileges="user",
                provenance_mechanism="official_k8s_sha256",
            )
        ],
    ),
    "helm": ToolCatalogueEntry(
        tool_id="helm",
        family="kubernetes",
        publisher="Helm / CNCF",
        official_source="https://helm.sh/docs/intro/install/",
        supported_platforms=["windows", "linux", "darwin"],
        version_probe_args=["version", "--short"],
        min_recommended_version="3.15.0",
        license="Apache-2.0",
        recipes=[
            ToolRecipe(
                method="WINGET",
                package_id_or_url="Helm.Helm",
                scope="user_profile",
                privileges="user",
                provenance_mechanism="winget_manifest_sha256",
            )
        ],
    ),
}


def parse_semver_tuple(raw: str | None) -> tuple[int, int, int] | None:
    if not raw:
        return None
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", raw)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def detect_project_tool_requirements(file_paths: list[str], file_contents: dict[str, str] | None = None) -> list[ProjectToolRequirement]:
    """Infer required vs recommended tools deterministically from actual repository files."""
    paths_low = [p.replace("\\", "/").lower() for p in file_paths]
    contents = file_contents or {}
    reqs: dict[str, ProjectToolRequirement] = {
        "git": ProjectToolRequirement(tool_id="git", necessity="required", source_evidence="version_control"),
    }
    if any(p.endswith(("pyproject.toml", "requirements.txt", "requirements-api.txt")) for p in paths_low):
        min_py = "3.11.0"
        pyproj = contents.get("pyproject.toml", "")
        m = re.search(r'requires-python\s*=\s*"[^"]*?(\d+\.\d+)', pyproj)
        if m:
            min_py = f"{m.group(1)}.0"
        reqs["python"] = ProjectToolRequirement(
            tool_id="python", necessity="required", source_evidence="pyproject.toml / requirements", min_version=min_py
        )
    if any(p.endswith("package.json") for p in paths_low):
        reqs["node"] = ProjectToolRequirement(
            tool_id="node", necessity="required", source_evidence="package.json", min_version="18.0.0"
        )
    if any(p.endswith(("dockerfile", "compose.yaml", "compose.yml", "docker-compose.yml")) for p in paths_low):
        reqs["docker"] = ProjectToolRequirement(
            tool_id="docker", necessity="recommended", source_evidence="Dockerfile / compose.yaml"
        )
    if any(p.endswith(".tf") or p.endswith(".tofu") for p in paths_low):
        reqs["opentofu"] = ProjectToolRequirement(
            tool_id="opentofu", necessity="required", source_evidence="Terraform/OpenTofu manifests", min_version="1.6.0"
        )
    if any("k8s" in p or "helm" in p or p.endswith("chart.yaml") for p in paths_low):
        reqs["kubectl"] = ProjectToolRequirement(
            tool_id="kubectl", necessity="recommended", source_evidence="Kubernetes manifests"
        )
    return list(reqs.values())


def select_installation_strategy(
    *,
    tool_id: str,
    installed_status: ToolReadinessStatus,
    platform_name: str = "windows",
) -> tuple[InstallStrategyKind, bool]:
    if installed_status in ("SATISFIED", "COMPATIBLE"):
        return "REUSE_EXISTING", False
    entry = CANONICAL_TOOL_CATALOGUE.get(tool_id)
    if entry is None or platform_name.lower() not in entry.supported_platforms:
        return "UNSUPPORTED", False
    for recipe in entry.recipes:
        if recipe.method == "PROJECT_VENV" and recipe.supported:
            return "PROJECT_VENV", False
        if recipe.method == "PORTABLE_BINARY" and recipe.supported:
            return "PORTABLE_BINARY", False
        if recipe.method == "WINGET" and platform_name.lower() == "windows" and recipe.supported:
            return "WINGET", False
        if recipe.method == "ADMIN_RESTRICTED":
            return "ADMIN_RESTRICTED", True
    return "UNSUPPORTED", False


def evaluate_environment_readiness(
    *,
    inventory: dict[str, Any],
    requirements: list[ProjectToolRequirement],
) -> list[EnvironmentToolAssessment]:
    """Compare Local Agent environment inventory against project requirements."""
    platform_name = str(inventory.get("os", "windows")).lower()
    tool_map = {str(t["tool"]): t for t in inventory.get("tools", []) if "tool" in t}
    out: list[EnvironmentToolAssessment] = []
    for req in requirements:
        inv = tool_map.get(req.tool_id)
        entry = CANONICAL_TOOL_CATALOGUE.get(req.tool_id)
        if entry and platform_name not in entry.supported_platforms:
            out.append(EnvironmentToolAssessment(
                tool_id=req.tool_id, necessity=req.necessity, status="UNSUPPORTED_PLATFORM",
                recommended_strategy="UNSUPPORTED", reason=f"Platform '{platform_name}' not supported.",
            ))
            continue
        if not inv or inv.get("status") == "NOT_INSTALLED":
            strat, elev = select_installation_strategy(tool_id=req.tool_id, installed_status="MISSING", platform_name=platform_name)
            out.append(EnvironmentToolAssessment(
                tool_id=req.tool_id, necessity=req.necessity, status="MISSING",
                recommended_strategy=strat, requires_elevation=elev,
                reason=f"Tool '{req.tool_id}' is missing on authorized device ({req.source_evidence}).",
            ))
            continue
        if inv.get("status") != "AVAILABLE":
            strat, elev = select_installation_strategy(tool_id=req.tool_id, installed_status="ENGINE_UNAVAILABLE", platform_name=platform_name)
            out.append(EnvironmentToolAssessment(
                tool_id=req.tool_id, necessity=req.necessity, status="ENGINE_UNAVAILABLE",
                installed_version=inv.get("version"), recommended_strategy=strat, requires_elevation=elev,
                reason=f"Tool '{req.tool_id}' probe status is {inv.get('status')}.",
            ))
            continue
        obs_ver = parse_semver_tuple(inv.get("version"))
        req_ver = parse_semver_tuple(req.min_version)
        if req_ver and obs_ver and obs_ver < req_ver:
            strat, elev = select_installation_strategy(tool_id=req.tool_id, installed_status="INCOMPATIBLE", platform_name=platform_name)
            out.append(EnvironmentToolAssessment(
                tool_id=req.tool_id, necessity=req.necessity, status="INCOMPATIBLE",
                installed_version=inv.get("version"), recommended_strategy=strat, requires_elevation=elev,
                reason=f"Installed {obs_ver} is older than minimum {req_ver}; preserving existing until upgrade approved.",
            ))
            continue
        out.append(EnvironmentToolAssessment(
            tool_id=req.tool_id, necessity=req.necessity, status="COMPATIBLE",
            installed_version=inv.get("version"), recommended_strategy="REUSE_EXISTING",
            reason=f"Compatible version installed ({inv.get('version')}); reusing existing installation.",
        ))
    return out


def build_tool_management_capability_manifests() -> list[CapabilityManifest]:
    return [
        CapabilityManifest(
            capability_id="tools.environment.inspect",
            technology="local_agent",
            mechanism="cli",
            maturity="T5",
            mutates_state=False,
            risk_level="R0",
            max_autonomy="L0",
            required_permissions=["device:read"],
        ),
        CapabilityManifest(
            capability_id="tools.requirements.discover",
            technology="local_agent",
            mechanism="cli",
            maturity="T5",
            mutates_state=False,
            risk_level="R0",
            max_autonomy="L0",
            required_permissions=["repo:read"],
        ),
        CapabilityManifest(
            capability_id="tools.install.propose",
            technology="local_agent",
            mechanism="cli",
            maturity="T4",
            mutates_state=False,
            risk_level="R1",
            max_autonomy="L1",
            required_permissions=["device:read"],
        ),
        CapabilityManifest(
            capability_id="tools.install.execute",
            technology="local_agent",
            mechanism="cli",
            maturity="T4",
            mutates_state=True,
            risk_level="R2",
            max_autonomy="L2",
            required_permissions=["device:install_user_scoped"],
        ),
    ]
