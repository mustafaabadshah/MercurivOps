from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel

ArtifactClassification = Literal[
    "PRESENT_VALID",
    "PRESENT_UNVERIFIED",
    "PRESENT_INCOMPLETE",
    "PRESENT_MISCONFIGURED",
    "PRESENT_INSECURE",
    "PRESENT_DEPRECATED",
    "MISSING_REQUIRED",
    "MISSING_OPTIONAL",
    "NOT_APPLICABLE",
]


class ClassifiedArtifact(BaseModel):
    path: str
    artifact_type: str
    classification: ArtifactClassification
    findings: list[str] = []
    recommended_action: str


def classify_repository_artifacts(docs: list[Any]) -> dict[str, Any]:
    """Classify discovered engineering artifacts with preserve-first semantics."""
    doc_list = list(docs or [])
    by_path = {str(getattr(d, "path", "")): str(getattr(d, "text", "")) for d in doc_list}
    lower_map = {p.lower(): (p, txt) for p, txt in by_path.items()}

    artifacts: list[ClassifiedArtifact] = []
    has_ci = False
    has_docker = False
    has_k8s = False
    has_iac = False

    for low_path, (orig_path, text) in lower_map.items():
        if low_path.endswith("dockerfile") or "/dockerfile" in low_path:
            has_docker = True
            findings = []
            if ":latest" in text:
                findings.append("Uses :latest base image tag")
            if "user " not in text.lower():
                findings.append("No non-root USER directive")
            cls: ArtifactClassification = "PRESENT_INSECURE" if findings else "PRESENT_VALID"
            action = "Propose minimal hardening patch (preserve existing structure)" if findings else "Preserve existing valid Dockerfile"
            artifacts.append(ClassifiedArtifact(path=orig_path, artifact_type="dockerfile", classification=cls, findings=findings, recommended_action=action))

        elif low_path.startswith(".github/workflows/") and low_path.endswith((".yml", ".yaml")):
            has_ci = True
            findings = []
            if "pull_request_target" in text:
                findings.append("Uses pull_request_target trigger")
            if "permissions:" not in text:
                findings.append("Missing explicit least-privilege permissions block")
            cls = "PRESENT_INSECURE" if "pull_request_target" in text else ("PRESENT_INCOMPLETE" if findings else "PRESENT_VALID")
            action = "Preserve working triggers/jobs and patch permissions" if findings else "Preserve existing valid GitHub Actions workflow"
            artifacts.append(ClassifiedArtifact(path=orig_path, artifact_type="github_actions", classification=cls, findings=findings, recommended_action=action))

        elif low_path.endswith("jenkinsfile"):
            has_ci = True
            artifacts.append(ClassifiedArtifact(path=orig_path, artifact_type="jenkinsfile", classification="PRESENT_UNVERIFIED", recommended_action="Preserve Jenkinsfile and validate via Jenkins connector"))

        elif low_path.endswith((".gitlab-ci.yml", "azure-pipelines.yml")):
            has_ci = True
            artifacts.append(ClassifiedArtifact(path=orig_path, artifact_type="ci_pipeline", classification="PRESENT_UNVERIFIED", recommended_action="Preserve existing CI configuration"))

        elif low_path.endswith((".tf", ".tofu")):
            has_iac = True
            findings = ["Hardcoded wildcard CIDR 0.0.0.0/0"] if "0.0.0.0/0" in text else []
            cls = "PRESENT_INSECURE" if findings else "PRESENT_UNVERIFIED"
            artifacts.append(ClassifiedArtifact(path=orig_path, artifact_type="iac_opentofu", classification=cls, findings=findings, recommended_action="Run tofu/terraform validate before recommending changes"))

        elif "kind: deployment" in text.lower() or "kind: service" in text.lower() or low_path.endswith("chart.yaml"):
            has_k8s = True
            artifacts.append(ClassifiedArtifact(path=orig_path, artifact_type="kubernetes", classification="PRESENT_UNVERIFIED", recommended_action="Validate Kubernetes manifests against cluster schema"))

    if not has_ci:
        artifacts.append(ClassifiedArtifact(path=".github/workflows/", artifact_type="ci_pipeline", classification="MISSING_REQUIRED", recommended_action="Compare feasible CI options (GitHub Actions / Jenkins / GitLab CI)"))
    if not has_k8s:
        artifacts.append(ClassifiedArtifact(path="k8s/", artifact_type="kubernetes", classification="NOT_APPLICABLE" if not has_docker else "MISSING_OPTIONAL", recommended_action="Do not introduce Kubernetes unless workload scale requires orchestration"))
    if not has_iac:
        artifacts.append(ClassifiedArtifact(path="infra/", artifact_type="iac_opentofu", classification="MISSING_OPTIONAL", recommended_action="Add OpenTofu/Terraform only if managed cloud provisioning is selected"))

    return {
        "total_files": len(doc_list),
        "has_ci": has_ci,
        "has_docker": has_docker,
        "has_k8s": has_k8s,
        "has_iac": has_iac,
        "artifacts": [a.model_dump() for a in artifacts],
    }


def build_engineering_assessment(docs: list[Any], *, project_id: str = "proj", revision: str = "HEAD") -> dict[str, Any]:
    """Produce a normalized, evidence-backed engineering assessment across languages, services, and artifacts."""
    doc_list = list(docs or [])
    inventory = classify_repository_artifacts(doc_list)
    languages: list[str] = []
    services: list[dict[str, str]] = []
    test_commands: list[str] = []
    env_names: set[str] = set()

    import re

    env_re = re.compile(r"(?:os\.getenv|process\.env\.)\(?[\"']?([A-Z][A-Z0-9_]{2,})[\"']?\)?")
    for d in doc_list:
        p = str(getattr(d, "path", ""))
        low = p.lower()
        txt = str(getattr(d, "text", ""))
        for m in env_re.findall(txt):
            env_names.add(m)
        if low.endswith((".py", "pyproject.toml", "requirements.txt")) and "Python" not in languages:
            languages.append("Python")
        if low.endswith(("package.json", ".ts", ".tsx", ".js")) and "JavaScript/TypeScript" not in languages:
            languages.append("JavaScript/TypeScript")
        if low.endswith("go.mod") and "Go" not in languages:
            languages.append("Go")
        if low.endswith("cargo.toml") and "Rust" not in languages:
            languages.append("Rust")
        if low.endswith(("pom.xml", "build.gradle")) and "Java" not in languages:
            languages.append("Java")
        if "fastapi" in txt.lower():
            services.append({"role": "backend_api", "framework": "FastAPI", "evidence_path": p, "revision": revision})
        if "next" in txt.lower() and low.endswith("package.json"):
            services.append({"role": "frontend_web", "framework": "Next.js", "evidence_path": p, "revision": revision})
        if "pytest" in txt.lower() and "pytest -q" not in test_commands:
            test_commands.append("pytest -q")
        if '"test"' in txt and low.endswith("package.json") and "npm test" not in test_commands:
            test_commands.append("npm test")

    return {
        "project_id": project_id,
        "revision": revision,
        "languages": languages,
        "services": services,
        "evidenced_test_commands": test_commands,
        "env_var_names": sorted(env_names)[:20],
        "inventory": inventory,
        "limitations": ["Static snapshot analysis only; live cluster/runtime probes not executed."] if doc_list else ["Empty repository snapshot."],
    }
