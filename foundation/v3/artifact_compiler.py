"""M46 Universal Engineering Artifact Compiler, Preserve-First Diffs & Static Validation."""

from __future__ import annotations

import difflib
import hashlib
import io
import json
import re
import shutil
import time
import uuid
import zipfile
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from foundation.v3.architecture_engine import ArchitectureGenerationResult
from foundation.v3.compatibility_engine import (
    CompatibilityEvaluationResult,
    M46ArtifactHandoff,
    export_m46_handoff,
)
from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import PipelineGenerationResult
from foundation.v3.requirements_engine import EngineeringRequirementsProfile

COMPILER_SCHEMA_VERSION = "m46.bundle.v1"
COMPILER_CATALOGUE_VERSION = "m46.compilers.v1"
M47_HANDOFF_VERSION = "m47.handoff.v1"

WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}

ArtifactMaturity = Literal[
    "A0_UNSUPPORTED",
    "A1_DRAFT",
    "A2_SYNTAX_VALIDATED",
    "A3_SCHEMA_VALIDATED",
    "A4_SEMANTICALLY_VALIDATED",
    "A5_TOOL_VALIDATED",
    "A6_EXECUTION_VERIFIED",
]

ChangeAction = Literal["PRESERVE", "CREATE", "MODIFY", "DEFER", "UNSUPPORTED", "CONFLICT"]


class StrictArtifactModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArtifactPlaceholder(StrictArtifactModel):
    key: str
    category: Literal["host", "domain", "registry", "credential_ref", "runtime", "capacity"]
    description: str
    required: bool = True
    sensitive: bool = False
    resolved_value: str | None = None


class ArtifactValidationResult(StrictArtifactModel):
    validator_id: str
    validator_version: str = "1.0.0"
    scope: Literal["syntax", "schema", "semantic", "constraint", "security", "cross_artifact", "native_tool"]
    input_hash: str
    status: Literal["PASS", "PARTIAL", "FAIL", "NOT_RUN", "NOT_APPLICABLE"]
    diagnostics: list[str] = Field(default_factory=list)
    limitations: str = ""


class ArtifactDiff(StrictArtifactModel):
    target_path: str
    expected_base_sha256: str | None = None
    proposed_sha256: str
    unified_diff: str


class ArtifactConstraintTrace(StrictArtifactModel):
    requirement_id: str
    key: str
    m42_m45_status: str
    artifact_status: Literal["SATISFIED", "VIOLATED", "UNKNOWN", "NOT_APPLICABLE"]
    artifact_paths: list[str] = Field(default_factory=list)
    explanation: str
    blocking: bool = False


class ArtifactRecord(StrictArtifactModel):
    artifact_id: str
    target_path: str
    artifact_format: Literal["yaml", "dockerfile", "groovy", "ini", "nginx", "markdown", "json", "python", "text"]
    technology: str
    compiler_id: str
    compiler_version: str
    action: ChangeAction
    source_stage_ids: list[str] = Field(default_factory=list)
    expected_base_sha256: str | None = None
    proposed_sha256: str
    content: str
    diff: ArtifactDiff | None = None
    placeholders: list[ArtifactPlaceholder] = Field(default_factory=list)
    validations: list[ArtifactValidationResult] = Field(default_factory=list)
    maturity: ArtifactMaturity = "A1_DRAFT"
    evidence_refs: list[str] = Field(default_factory=list)


class ArtifactCompilerDefinition(StrictArtifactModel):
    compiler_id: str
    version: str = "1.0.0"
    technology: str
    title: str
    supported_formats: list[str] = Field(default_factory=list)
    supported_strategies: list[str] = Field(default_factory=list)
    supported_topologies: list[str] = Field(default_factory=list)
    output_paths: list[str] = Field(default_factory=list)
    supports_modify: bool = True
    supported: bool = True
    maturity_ceiling: ArtifactMaturity = "A4_SEMANTICALLY_VALIDATED"


class ArtifactChangeDecision(StrictArtifactModel):
    target_path: str
    technology: str
    action: ChangeAction
    reason: str


class ArtifactCompilationPlan(StrictArtifactModel):
    plan_id: str
    decisions: list[ArtifactChangeDecision] = Field(default_factory=list)
    unsupported_technologies: list[str] = Field(default_factory=list)


class ArtifactCompilationRequest(StrictArtifactModel):
    workspace_id: str
    project_id: str
    candidate_id: str
    allow_conditional_draft: bool = True


class NativeValidatorStatus(StrictArtifactModel):
    tool: str
    status: Literal["AVAILABLE_AND_RUN", "AVAILABLE_BUT_BLOCKED", "NOT_INSTALLED", "UNSUPPORTED", "NOT_RUN"]
    note: str = ""


class ArtifactBundle(StrictArtifactModel):
    bundle_id: str
    workspace_id: str
    project_id: str
    schema_version: str = COMPILER_SCHEMA_VERSION
    compiler_catalogue_version: str = COMPILER_CATALOGUE_VERSION
    requirements_revision: int
    source_revision: str | None = None
    architecture_candidate_id: str
    architecture_fingerprint: str
    pipeline_candidate_id: str
    pipeline_fingerprint: str
    evaluation_id: str
    bundle_fingerprint: str = ""
    created_at: int = Field(default_factory=lambda: int(time.time()))
    status: Literal["COMPILED", "COMPILED_WITH_PLACEHOLDERS", "PARTIAL_UNSUPPORTED", "BLOCKED", "STALE"]
    plan: ArtifactCompilationPlan
    artifacts: list[ArtifactRecord] = Field(default_factory=list)
    placeholders: list[ArtifactPlaceholder] = Field(default_factory=list)
    constraint_trace: list[ArtifactConstraintTrace] = Field(default_factory=list)
    cross_artifact_validations: list[ArtifactValidationResult] = Field(default_factory=list)
    native_validators: list[NativeValidatorStatus] = Field(default_factory=list)
    overall_maturity: ArtifactMaturity = "A1_DRAFT"
    apply_governance_envelope: dict[str, Any] = Field(default_factory=dict)
    stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class M47CostIntelligenceHandoff(StrictArtifactModel):
    handoff_version: str = M47_HANDOFF_VERSION
    bundle_id: str
    bundle_fingerprint: str
    workspace_id: str
    project_id: str
    requirements_revision: int
    architecture_candidate_id: str
    pipeline_candidate_id: str
    ci_engine: str
    runner_environment: str
    deployment_targets: list[str] = Field(default_factory=list)
    existing_resources: list[str] = Field(default_factory=list)
    new_resources: list[str] = Field(default_factory=list)
    database_requirements: list[str] = Field(default_factory=list)
    budget: dict[str, Any] = Field(default_factory=dict)
    unknown_usage_quantities: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)


def validate_safe_artifact_path(rel_path: str) -> str:
    """Enforce strict canonical relative path containment for generated/modified artifacts."""
    cleaned = rel_path.replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or ".." in PurePosixPath(cleaned).parts:
        raise ValueError(f"Unsafe artifact path '{rel_path}': traversal or absolute paths are prohibited.")
    if ":" in cleaned or cleaned.startswith("//"):
        raise ValueError(f"Unsafe artifact path '{rel_path}': drive letters, UNC paths, or ADS are prohibited.")
    parts = PurePosixPath(cleaned).parts
    for part in parts:
        stem = part.split(".")[0].upper()
        if stem in WINDOWS_RESERVED_NAMES:
            raise ValueError(f"Unsafe artifact path '{rel_path}': reserved Windows device name '{part}'.")
    low = cleaned.lower()
    if low.startswith(".git/") or low == ".git" or low == ".env" or low.endswith("/.env") or low.endswith((".pem", ".key")):
        raise ValueError(f"Protected path '{rel_path}' cannot be overwritten by artifact compilation.")
    return cleaned


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _build_diff(path: str, old_text: str | None, new_text: str) -> ArtifactDiff:
    old_lines = (old_text or "").splitlines(keepends=True)
    new_lines = new_text.splitlines(keepends=True)
    diff_str = "".join(difflib.unified_diff(old_lines, new_lines, fromfile=f"a/{path}", tofile=f"b/{path}"))
    return ArtifactDiff(
        target_path=path,
        expected_base_sha256=_sha256(old_text) if old_text is not None else None,
        proposed_sha256=_sha256(new_text),
        unified_diff=diff_str,
    )


class _StrictYamlLoader(yaml.SafeLoader):
    pass


def _reject_duplicate_keys(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key is True and isinstance(key_node, yaml.ScalarNode) and key_node.value.lower() == "on":
            key = key_node.value.lower()
        if key in mapping:
            raise yaml.YAMLError(f"Duplicate YAML key detected: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictYamlLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _reject_duplicate_keys)


def _validate_yaml_syntax_and_schema(
    content: str,
    required_keys: tuple[str, ...],
    content_hash: str,
) -> list[ArtifactValidationResult]:
    results: list[ArtifactValidationResult] = []
    if len(content.encode("utf-8")) > 256_000:
        return [ArtifactValidationResult(
            validator_id="val_yaml_size", scope="syntax", input_hash=content_hash,
            status="FAIL", diagnostics=["Artifact exceeds 256 KB size cap."],
        )]
    try:
        parsed = yaml.load(content, Loader=_StrictYamlLoader)
    except yaml.YAMLError as exc:
        return [ArtifactValidationResult(
            validator_id="val_yaml_syntax", scope="syntax", input_hash=content_hash,
            status="FAIL", diagnostics=[f"YAML parse error: {exc}"],
        )]
    if not isinstance(parsed, dict):
        return [ArtifactValidationResult(
            validator_id="val_yaml_syntax", scope="syntax", input_hash=content_hash,
            status="FAIL", diagnostics=["Top-level YAML document must be a mapping."],
        )]
    results.append(ArtifactValidationResult(
        validator_id="val_yaml_syntax", scope="syntax", input_hash=content_hash,
        status="PASS", limitations="YAML syntax verified; full remote platform schema not evaluated.",
    ))
    missing = [k for k in required_keys if k not in parsed]
    results.append(ArtifactValidationResult(
        validator_id="val_yaml_schema", scope="schema", input_hash=content_hash,
        status="FAIL" if missing else "PASS",
        diagnostics=[f"Missing required schema keys: {missing}"] if missing else [],
    ))
    return results


def _validate_security_static(artifact: ArtifactRecord) -> ArtifactValidationResult:
    diags: list[str] = []
    text = artifact.content
    if re.search(r"(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,}|PASSWORD\s*=\s*['\"]?[^\s${}'\"]{6,})", text):
        diags.append("Potential embedded credential or secret literal detected.")
    if "pull_request_target" in text and "actions/checkout" in text:
        diags.append("Unsafe pull_request_target combined with actions/checkout.")
    if re.search(r"\$\{\{\s*github\.event\.", text):
        diags.append("Direct interpolation of untrusted github.event context in shell script.")
    if "privileged: true" in text:
        diags.append("Privileged container execution is prohibited.")
    if "/var/run/docker.sock" in text:
        diags.append("Mounting /var/run/docker.sock is prohibited.")
    if re.search(r"FROM\s+\S+:latest\b", text):
        diags.append("Dockerfile uses unpinned :latest base tag.")
    return ArtifactValidationResult(
        validator_id="val_static_security", scope="security", input_hash=artifact.proposed_sha256,
        status="FAIL" if diags else "PASS", diagnostics=diags,
        limitations="Static pattern-based security checks only; runtime behavior unverified.",
    )


CompilerFn = Callable[
    [M46ArtifactHandoff, ProjectIntelligenceSnapshot, dict[str, str], EngineeringRequirementsProfile],
    tuple[list[ArtifactRecord], list[ArtifactPlaceholder]],
]


class ArtifactCompilerRegistry:
    """Extensible versioned registry of reviewed engineering artifact compilers."""

    def __init__(self, version: str = COMPILER_CATALOGUE_VERSION) -> None:
        self.version = version
        self._defs: dict[str, ArtifactCompilerDefinition] = {}
        self._fns: dict[str, CompilerFn] = {}

    def register(self, definition: ArtifactCompilerDefinition, fn: CompilerFn | None = None) -> None:
        self._defs[definition.compiler_id] = definition
        if fn is not None:
            self._fns[definition.compiler_id] = fn

    def list_compilers(self) -> list[ArtifactCompilerDefinition]:
        return list(self._defs.values())

    def get(self, compiler_id: str) -> tuple[ArtifactCompilerDefinition | None, CompilerFn | None]:
        return self._defs.get(compiler_id), self._fns.get(compiler_id)


def _detect_commands(snapshot: ProjectIntelligenceSnapshot, raw_texts: dict[str, str] | None = None) -> tuple[str, str]:
    files = snapshot.files
    texts = raw_texts or {}
    has_py = any(f.language == "python" for f in files.values())
    has_js = any(f.language in {"javascript", "typescript"} for f in files.values()) or "package.json" in files
    has_py_tests = any(
        "test_" in p or "/tests/" in p or p.startswith("tests/")
        for p in files
    ) or any("pytest" in t.lower() for k, t in texts.items() if k.endswith(("requirements.txt", "pyproject.toml")))
    pkg_text = texts.get("package.json", "")
    has_node_build = '"build"' in pkg_text
    has_node_test = '"test"' in pkg_text

    if has_py:
        test_cmd = "pytest -q" if has_py_tests else "echo 'No Python test suite detected'"
        build_cmd = "python -m compileall ."
    elif has_js:
        test_cmd = "npm test" if has_node_test else "echo 'No Node test script detected'"
        build_cmd = "npm run build" if has_node_build else "echo 'No Node build script detected'"
    else:
        test_cmd = "echo 'No test runner detected'"
        build_cmd = "echo 'No build step'"
    return test_cmd, build_cmd


def _compile_github_actions(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    path = validate_safe_artifact_path(".github/workflows/ci.yml")
    existing = raw_texts.get(path)
    test_cmd, build_cmd = _detect_commands(snapshot, raw_texts)
    has_py = any(f.language == "python" for f in snapshot.files.values())
    setup_step = (
        "      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.12'\n"
        if has_py
        else "      - uses: actions/setup-node@v4\n        with:\n          node-version: '20'\n"
    )
    deploy_strat = handoff.selected_strategies.get("deploy", "deploy_ssh_native")
    deploy_note = "echo 'Deploy stage requires approved MercurivOps execution gate'"

    if existing is not None:
        # Preserve existing working workflow without overwriting it
        return [ArtifactRecord(
            artifact_id="art_gha_ci", target_path=path, artifact_format="yaml", technology="github_actions",
            compiler_id="comp_github_actions", compiler_version="1.0.0", action="PRESERVE",
            source_stage_ids=[s.stage_id for s in handoff.stages],
            expected_base_sha256=_sha256(existing), proposed_sha256=_sha256(existing),
            content=existing, diff=None, evidence_refs=[path],
        )], []

    content = (
        "name: MercurivOps CI\n"
        "on:\n"
        "  push:\n"
        "    branches: [main]\n"
        "  pull_request:\n"
        "    branches: [main]\n"
        "permissions:\n"
        "  contents: read\n"
        "jobs:\n"
        "  test_and_build:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        f"{setup_step}"
        f"      - name: Run tests\n        run: {test_cmd}\n"
        f"      - name: Build application\n        run: {build_cmd}\n"
        "  deploy_preview_gate:\n"
        "    needs: [test_and_build]\n"
        "    if: github.event_name == 'push'\n"
        "    runs-on: ubuntu-latest\n"
        "    environment: production-approval\n"
        "    steps:\n"
        f"      - name: Governed deployment ({deploy_strat})\n        run: {deploy_note}\n"
    )
    return [ArtifactRecord(
        artifact_id="art_gha_ci", target_path=path, artifact_format="yaml", technology="github_actions",
        compiler_id="comp_github_actions", compiler_version="1.0.0", action="CREATE",
        source_stage_ids=[s.stage_id for s in handoff.stages],
        expected_base_sha256=None, proposed_sha256=_sha256(content),
        content=content, diff=_build_diff(path, None, content),
        placeholders=[ArtifactPlaceholder(
            key="GHA_DEPLOY_TARGET", category="host",
            description="Production environment approval reviewers and target secret references must be configured in GitHub.",
            required=True, sensitive=False,
        )],
        evidence_refs=[handoff.pipeline_candidate_id],
    )], []


def _compile_jenkins(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    path = validate_safe_artifact_path("Jenkinsfile")
    existing = raw_texts.get(path)
    if existing is not None:
        return [ArtifactRecord(
            artifact_id="art_jenkins", target_path=path, artifact_format="groovy", technology="jenkins",
            compiler_id="comp_jenkins", compiler_version="1.0.0", action="PRESERVE",
            expected_base_sha256=_sha256(existing), proposed_sha256=_sha256(existing),
            content=existing, evidence_refs=[path],
        )], []

    test_cmd, build_cmd = _detect_commands(snapshot, raw_texts)
    content = (
        "pipeline {\n"
        "  agent any\n"
        "  stages {\n"
        "    stage('Test') {\n"
        f"      steps {{ sh '{test_cmd}' }}\n"
        "    }\n"
        "    stage('Build') {\n"
        f"      steps {{ sh '{build_cmd}' }}\n"
        "    }\n"
        "    stage('Approval') {\n"
        "      steps { input message: 'Approve deployment?' }\n"
        "    }\n"
        "    stage('Deploy') {\n"
        "      steps { echo 'Governed deploy gate' }\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    return [ArtifactRecord(
        artifact_id="art_jenkins", target_path=path, artifact_format="groovy", technology="jenkins",
        compiler_id="comp_jenkins", compiler_version="1.0.0", action="CREATE",
        source_stage_ids=[s.stage_id for s in handoff.stages],
        proposed_sha256=_sha256(content), content=content, diff=_build_diff(path, None, content),
        evidence_refs=[handoff.pipeline_candidate_id],
    )], []


def _compile_gitlab_ci(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    path = validate_safe_artifact_path(".gitlab-ci.yml")
    existing = raw_texts.get(path)
    if existing is not None:
        return [ArtifactRecord(
            artifact_id="art_gitlab", target_path=path, artifact_format="yaml", technology="gitlab_ci",
            compiler_id="comp_gitlab_ci", compiler_version="1.0.0", action="PRESERVE",
            expected_base_sha256=_sha256(existing), proposed_sha256=_sha256(existing),
            content=existing, evidence_refs=[path],
        )], []

    test_cmd, build_cmd = _detect_commands(snapshot, raw_texts)
    content = (
        "stages:\n"
        "  - test\n"
        "  - build\n"
        "  - deploy\n\n"
        "test_job:\n"
        "  stage: test\n"
        "  script:\n"
        f"    - {test_cmd}\n\n"
        "build_job:\n"
        "  stage: build\n"
        "  needs: [test_job]\n"
        "  script:\n"
        f"    - {build_cmd}\n\n"
        "deploy_job:\n"
        "  stage: deploy\n"
        "  needs: [build_job]\n"
        "  when: manual\n"
        "  script:\n"
        "    - echo \"Governed deployment gate\"\n"
    )
    return [ArtifactRecord(
        artifact_id="art_gitlab", target_path=path, artifact_format="yaml", technology="gitlab_ci",
        compiler_id="comp_gitlab_ci", compiler_version="1.0.0", action="CREATE",
        source_stage_ids=[s.stage_id for s in handoff.stages],
        proposed_sha256=_sha256(content), content=content, diff=_build_diff(path, None, content),
        evidence_refs=[handoff.pipeline_candidate_id],
    )], []


def _compile_dockerfile(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    path = validate_safe_artifact_path("Dockerfile")
    existing = raw_texts.get(path)
    if existing is not None:
        return [ArtifactRecord(
            artifact_id="art_dockerfile", target_path=path, artifact_format="dockerfile", technology="docker",
            compiler_id="comp_dockerfile", compiler_version="1.0.0", action="PRESERVE",
            expected_base_sha256=_sha256(existing), proposed_sha256=_sha256(existing),
            content=existing, evidence_refs=[path],
        )], []

    has_py = any(f.language == "python" for f in snapshot.files.values())
    if has_py:
        content = (
            "FROM python:3.12-slim\n"
            "WORKDIR /app\n"
            "RUN useradd --create-home appuser\n"
            "COPY . /app\n"
            "USER appuser\n"
            "EXPOSE 8000\n"
            'CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]\n'
        )
    else:
        content = (
            "FROM node:20-alpine\n"
            "WORKDIR /app\n"
            "COPY package*.json ./\n"
            "RUN npm ci --omit=dev\n"
            "COPY . .\n"
            "USER node\n"
            "EXPOSE 3000\n"
            'CMD ["npm", "start"]\n'
        )
    return [ArtifactRecord(
        artifact_id="art_dockerfile", target_path=path, artifact_format="dockerfile", technology="docker",
        compiler_id="comp_dockerfile", compiler_version="1.0.0", action="CREATE",
        proposed_sha256=_sha256(content), content=content, diff=_build_diff(path, None, content),
        evidence_refs=[handoff.architecture_candidate_id],
    )], []


def _compile_compose(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    path = "compose.yaml" if "compose.yaml" in raw_texts or "docker-compose.yml" not in raw_texts else "docker-compose.yml"
    path = validate_safe_artifact_path(path)
    existing = raw_texts.get(path)
    if existing is not None:
        try:
            parsed = yaml.load(existing, Loader=_StrictYamlLoader)
        except yaml.YAMLError:
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("services"), dict):
            services = parsed["services"]
            modified = False
            for svc in services.values():
                if isinstance(svc, dict) and "healthcheck" not in svc:
                    svc["healthcheck"] = {
                        "test": ["CMD", "python", "-c", "print('ok')"],
                        "interval": "30s",
                        "timeout": "5s",
                        "retries": 3,
                    }
                    modified = True
            if not modified:
                return [ArtifactRecord(
                    artifact_id="art_compose", target_path=path, artifact_format="yaml", technology="docker_compose",
                    compiler_id="comp_compose", compiler_version="1.0.0", action="PRESERVE",
                    expected_base_sha256=_sha256(existing), proposed_sha256=_sha256(existing),
                    content=existing, evidence_refs=[path],
                )], []
            new_content = yaml.safe_dump(parsed, sort_keys=False)
            return [ArtifactRecord(
                artifact_id="art_compose", target_path=path, artifact_format="yaml", technology="docker_compose",
                compiler_id="comp_compose", compiler_version="1.0.0", action="MODIFY",
                expected_base_sha256=_sha256(existing), proposed_sha256=_sha256(new_content),
                content=new_content, diff=_build_diff(path, existing, new_content),
                evidence_refs=[path],
            )], []

    # Create new compose.yaml preserving external PostgreSQL via DATABASE_URL env reference (never creating a replacement DB!)
    content = (
        "services:\n"
        "  app:\n"
        "    build:\n"
        "      context: .\n"
        "      dockerfile: Dockerfile\n"
        "    ports:\n"
        '      - "8000:8000"\n'
        "    environment:\n"
        "      - DATABASE_URL=${DATABASE_URL}\n"
        "    healthcheck:\n"
        '      test: ["CMD", "python", "-c", "print(\'ok\')"]\n'
        "      interval: 30s\n"
        "      timeout: 5s\n"
        "      retries: 3\n"
    )
    return [ArtifactRecord(
        artifact_id="art_compose", target_path=path, artifact_format="yaml", technology="docker_compose",
        compiler_id="comp_compose", compiler_version="1.0.0", action="CREATE",
        proposed_sha256=_sha256(content), content=content, diff=_build_diff(path, None, content),
        placeholders=[ArtifactPlaceholder(
            key="DATABASE_URL", category="credential_ref",
            description="Existing database connection URI provided via runtime secret environment.",
            required=True, sensitive=True,
        )],
        evidence_refs=[handoff.architecture_candidate_id],
    )], []


def _compile_native_service(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    svc_path = validate_safe_artifact_path("deploy/systemd/mercurivops-app.service")
    ngx_path = validate_safe_artifact_path("deploy/nginx/app.conf")
    svc_content = (
        "[Unit]\n"
        "Description=MercurivOps Managed Application\n"
        "After=network.target\n\n"
        "[Service]\n"
        "User=appuser\n"
        "WorkingDirectory=/opt/mercurivops/app\n"
        "ExecStart=/opt/mercurivops/.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000\n"
        "Restart=on-failure\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
    ngx_content = (
        "server {\n"
        "    listen 80;\n"
        "    server_name ${APP_DOMAIN};\n"
        "    location / {\n"
        "        proxy_pass http://127.0.0.1:8000;\n"
        "    }\n"
        "}\n"
    )
    phs = [
        ArtifactPlaceholder(key="APP_DOMAIN", category="domain", description="Target domain name for Nginx server_name.", required=True),
        ArtifactPlaceholder(key="VPS_SSH_HOST", category="host", description="Approved SSH target hostname.", required=True),
    ]
    return [
        ArtifactRecord(
            artifact_id="art_systemd", target_path=svc_path, artifact_format="ini", technology="systemd",
            compiler_id="comp_native_service", compiler_version="1.0.0", action="CREATE",
            proposed_sha256=_sha256(svc_content), content=svc_content, diff=_build_diff(svc_path, None, svc_content),
            placeholders=phs, evidence_refs=[handoff.architecture_candidate_id],
        ),
        ArtifactRecord(
            artifact_id="art_nginx", target_path=ngx_path, artifact_format="nginx", technology="nginx",
            compiler_id="comp_native_service", compiler_version="1.0.0", action="CREATE",
            proposed_sha256=_sha256(ngx_content), content=ngx_content, diff=_build_diff(ngx_path, None, ngx_content),
            placeholders=phs, evidence_refs=[handoff.architecture_candidate_id],
        ),
    ], phs


def _compile_kubernetes(
    handoff: M46ArtifactHandoff,
    _snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    dep_path = validate_safe_artifact_path("k8s/deployment.yaml")
    svc_path = validate_safe_artifact_path("k8s/service.yaml")
    dep_content = (
        "apiVersion: apps/v1\n"
        "kind: Deployment\n"
        "metadata:\n"
        "  name: mercurivops-app\n"
        "spec:\n"
        "  replicas: 1\n"
        "  selector:\n"
        "    matchLabels:\n"
        "      app: mercurivops-app\n"
        "  template:\n"
        "    metadata:\n"
        "      labels:\n"
        "        app: mercurivops-app\n"
        "    spec:\n"
        "      securityContext:\n"
        "        runAsNonRoot: true\n"
        "      containers:\n"
        "        - name: app\n"
        "          image: ${CONTAINER_IMAGE}\n"
        "          ports:\n"
        "            - containerPort: 8000\n"
        "          securityContext:\n"
        "            allowPrivilegeEscalation: false\n"
    )
    svc_content = (
        "apiVersion: v1\n"
        "kind: Service\n"
        "metadata:\n"
        "  name: mercurivops-app\n"
        "spec:\n"
        "  selector:\n"
        "    app: mercurivops-app\n"
        "  ports:\n"
        "    - port: 80\n"
        "      targetPort: 8000\n"
    )
    ph = ArtifactPlaceholder(key="CONTAINER_IMAGE", category="registry", description="Pinned container image URI/digest.", required=True)
    return [
        ArtifactRecord(
            artifact_id="art_k8s_dep", target_path=dep_path, artifact_format="yaml", technology="kubernetes",
            compiler_id="comp_kubernetes", compiler_version="1.0.0",
            action="PRESERVE" if dep_path in raw_texts else "CREATE",
            expected_base_sha256=_sha256(raw_texts[dep_path]) if dep_path in raw_texts else None,
            proposed_sha256=_sha256(raw_texts[dep_path]) if dep_path in raw_texts else _sha256(dep_content),
            content=raw_texts[dep_path] if dep_path in raw_texts else dep_content,
            diff=None if dep_path in raw_texts else _build_diff(dep_path, None, dep_content),
            placeholders=[ph],
        ),
        ArtifactRecord(
            artifact_id="art_k8s_svc", target_path=svc_path, artifact_format="yaml", technology="kubernetes",
            compiler_id="comp_kubernetes", compiler_version="1.0.0", action="CREATE",
            proposed_sha256=_sha256(svc_content), content=svc_content, diff=_build_diff(svc_path, None, svc_content),
        ),
    ], [ph]


def _compile_mage(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    """Emit Mage OSS pipeline metadata + decorated block files (static; runtime UNVERIFIED)."""
    if any(s.logical_role in {"data_preparation", "model_training"} for s in handoff.stages):
        return _compile_mage_mlops(handoff, snapshot, raw_texts, _profile)
    base = "pipelines/orders"
    metadata = (
        "blocks:\n"
        "  - uuid: ingest\n    type: data_loader\n    upstream_blocks: []\n    downstream_blocks: [validate]\n"
        "  - uuid: validate\n    type: transformer\n    upstream_blocks: [ingest]\n    downstream_blocks: [transform]\n"
        "  - uuid: transform\n    type: transformer\n    upstream_blocks: [validate]\n    downstream_blocks: [load]\n"
        "  - uuid: load\n    type: data_exporter\n    upstream_blocks: [transform]\n    downstream_blocks: [quality]\n"
        "  - uuid: quality\n    type: test\n    upstream_blocks: [load]\n    downstream_blocks: []\n"
    )
    blocks = {
        "ingest.py": (
            "from mage_ai.data_preparation.decorators import data_loader\n"
            "from mage_ai.io.file import FileIO\n"
            "from pandas import DataFrame\n\n\n"
            "@data_loader\n"
            "def load_orders(**kwargs) -> DataFrame:\n"
            "    return FileIO().load(\"data/orders.csv\")\n"
        ),
        "validate.py": (
            "from mage_ai.data_preparation.decorators import transformer\n"
            "from pandas import DataFrame\n\n"
            "REQUIRED = (\"record_id\", \"category\", \"quantity\", \"unit_price\")\n\n\n"
            "@transformer\n"
            "def validate_schema(df: DataFrame, **kwargs) -> DataFrame:\n"
            "    missing = [c for c in REQUIRED if c not in df.columns]\n"
            "    if missing:\n"
            "        raise ValueError(\"missing_columns:\" + \",\".join(missing))\n"
            "    return df\n"
        ),
        "transform.py": (
            "from decimal import Decimal\n\n"
            "from mage_ai.data_preparation.decorators import transformer\n"
            "from pandas import DataFrame\n\n\n"
            "@transformer\n"
            "def transform_orders(df: DataFrame, **kwargs) -> DataFrame:\n"
            "    df = df.copy()\n"
            "    df[\"total\"] = df.apply(\n"
            "        lambda r: float((Decimal(int(r[\"quantity\"])) * Decimal(str(r[\"unit_price\"]))).quantize(Decimal(\"0.01\"))),\n"
            "        axis=1,\n"
            "    )\n"
            "    return df.sort_values(\"record_id\").reset_index(drop=True)\n"
        ),
        "load.py": (
            "from mage_ai.data_preparation.decorators import data_exporter\n"
            "from pandas import DataFrame\n\n\n"
            "@data_exporter\n"
            "def export_orders(df: DataFrame, **kwargs) -> None:\n"
            "    df.to_csv(\"output/orders_transformed.csv\", index=False)\n"
        ),
        "quality.py": (
            "from mage_ai.data_preparation.decorators import test\n"
            "from pandas import DataFrame\n\n\n"
            "@test\n"
            "def test_totals_non_negative(df: DataFrame) -> None:\n"
            "    assert (df[\"total\"] >= 0).all(), \"negative totals detected\"\n"
        ),
    }
    requirements = (
        "mage-ai\n"
        "# Draft artifact: Mage OSS runtime version pin and installation are UNVERIFIED;\n"
        "# this bundle was statically validated only and was not executed on a Mage runtime.\n"
    )

    artifacts: list[ArtifactRecord] = []
    stage_ids = [s.stage_id for s in handoff.stages]

    def record(rel_path: str, fmt: Literal["yaml", "python", "text"], content: str) -> ArtifactRecord:
        path = validate_safe_artifact_path(rel_path)
        existing = raw_texts.get(path)
        if existing is not None:
            return ArtifactRecord(
                artifact_id=f"art_mage_{path.replace('/', '_')}", target_path=path, artifact_format=fmt,
                technology="mage", compiler_id="comp_mage", compiler_version="1.0.0", action="PRESERVE",
                source_stage_ids=stage_ids, expected_base_sha256=_sha256(existing),
                proposed_sha256=_sha256(existing), content=existing, diff=None, evidence_refs=[path],
            )
        return ArtifactRecord(
            artifact_id=f"art_mage_{path.replace('/', '_')}", target_path=path, artifact_format=fmt,
            technology="mage", compiler_id="comp_mage", compiler_version="1.0.0", action="CREATE",
            source_stage_ids=stage_ids, expected_base_sha256=None, proposed_sha256=_sha256(content),
            content=content, diff=_build_diff(path, None, content), evidence_refs=[handoff.pipeline_candidate_id],
        )

    artifacts.append(record(f"{base}/metadata.yaml", "yaml", metadata))
    for name, content in blocks.items():
        artifacts.append(record(f"{base}/blocks/{name}", "python", content))
    artifacts.append(record(f"{base}/requirements.txt", "text", requirements))

    placeholders = [ArtifactPlaceholder(
        key="MAGE_RUNTIME_CONNECTION", category="runtime",
        description="Provision a Mage OSS runtime and record a verified Mage API connection before execution.",
        required=True, sensitive=False,
    )]
    return artifacts, placeholders


def _compile_mage_mlops(
    handoff: M46ArtifactHandoff,
    snapshot: ProjectIntelligenceSnapshot,
    raw_texts: dict[str, str],
    _profile: EngineeringRequirementsProfile,
) -> tuple[list[ArtifactRecord], list[ArtifactPlaceholder]]:
    """Distinct MLOps Mage pipeline (data-prep -> train -> evaluate -> persist -> batch inference)."""
    base = "pipelines/model_ops"
    metadata = (
        "blocks:\n"
        "  - uuid: prepare\n    type: transformer\n    upstream_blocks: []\n    downstream_blocks: [train]\n"
        "  - uuid: train\n    type: transformer\n    upstream_blocks: [prepare]\n    downstream_blocks: [evaluate, persist]\n"
        "  - uuid: evaluate\n    type: test\n    upstream_blocks: [train]\n    downstream_blocks: []\n"
        "  - uuid: persist\n    type: data_exporter\n    upstream_blocks: [train]\n    downstream_blocks: [infer]\n"
        "  - uuid: infer\n    type: transformer\n    upstream_blocks: [persist]\n    downstream_blocks: []\n"
    )
    blocks = {
        "prepare.py": (
            "from mage_ai.data_preparation.decorators import transformer\n"
            "from pandas import DataFrame\n\n\n"
            "@transformer\n"
            "def prepare_features(df: DataFrame, **kwargs) -> DataFrame:\n"
            "    return df.dropna().reset_index(drop=True)\n"
        ),
        "train.py": (
            "from mage_ai.data_preparation.decorators import transformer\n"
            "from pandas import DataFrame\n\n\n"
            "@transformer\n"
            "def train_model(df: DataFrame, **kwargs) -> dict:\n"
            "    # Deterministic lightweight reference 'model': the mean of the target column.\n"
            "    return {\"model_type\": \"mean_baseline\", \"mean_target\": float(df[\"target\"].mean())}\n"
        ),
        "evaluate.py": (
            "from mage_ai.data_preparation.decorators import test\n\n\n"
            "@test\n"
            "def evaluate_metrics(model: dict) -> None:\n"
            "    assert \"mean_target\" in model, \"missing model estimate\"\n"
        ),
        "persist_model.py": (
            "import json\n\n"
            "from mage_ai.data_preparation.decorators import data_exporter\n\n\n"
            "@data_exporter\n"
            "def persist_model(model: dict, **kwargs) -> None:\n"
            "    with open(\"output/model_artifact.json\", \"w\", encoding=\"utf-8\") as handle:\n"
            "        json.dump(model, handle, sort_keys=True)\n"
        ),
        "batch_inference.py": (
            "from mage_ai.data_preparation.decorators import transformer\n"
            "from pandas import DataFrame\n\n\n"
            "@transformer\n"
            "def batch_inference(df: DataFrame, model: dict, **kwargs) -> DataFrame:\n"
            "    df = df.copy()\n"
            "    df[\"prediction\"] = model.get(\"mean_target\", 0.0)\n"
            "    return df\n"
        ),
    }
    requirements = (
        "mage-ai\n"
        "# MLOps draft: engineering artifacts only. Model training/inference were NOT executed;\n"
        "# a Mage OSS runtime is required and is UNVERIFIED.\n"
    )
    stage_ids = [s.stage_id for s in handoff.stages]

    def record(rel_path: str, fmt: Literal["yaml", "python", "text"], content: str) -> ArtifactRecord:
        path = validate_safe_artifact_path(rel_path)
        existing = raw_texts.get(path)
        if existing is not None:
            return ArtifactRecord(
                artifact_id=f"art_mage_{path.replace('/', '_')}", target_path=path, artifact_format=fmt,
                technology="mage", compiler_id="comp_mage", compiler_version="1.0.0", action="PRESERVE",
                source_stage_ids=stage_ids, expected_base_sha256=_sha256(existing),
                proposed_sha256=_sha256(existing), content=existing, diff=None, evidence_refs=[path],
            )
        return ArtifactRecord(
            artifact_id=f"art_mage_{path.replace('/', '_')}", target_path=path, artifact_format=fmt,
            technology="mage", compiler_id="comp_mage", compiler_version="1.0.0", action="CREATE",
            source_stage_ids=stage_ids, expected_base_sha256=None, proposed_sha256=_sha256(content),
            content=content, diff=_build_diff(path, None, content), evidence_refs=[handoff.pipeline_candidate_id],
        )

    artifacts = [record(f"{base}/metadata.yaml", "yaml", metadata)]
    artifacts.extend(record(f"{base}/blocks/{name}", "python", content) for name, content in blocks.items())
    artifacts.append(record(f"{base}/requirements.txt", "text", requirements))
    placeholders = [ArtifactPlaceholder(
        key="MAGE_MLOPS_RUNTIME", category="runtime",
        description="Provision a Mage OSS runtime for the MLOps pipeline; training/inference are not executed here.",
        required=True, sensitive=False,
    )]
    return artifacts, placeholders


def build_default_compiler_registry() -> ArtifactCompilerRegistry:
    reg = ArtifactCompilerRegistry(version=COMPILER_CATALOGUE_VERSION)
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_github_actions", technology="github_actions", title="GitHub Actions Workflow Compiler",
            supported_formats=["yaml"], supported_strategies=["ci_github_actions"],
            supported_topologies=["all"], output_paths=[".github/workflows/ci.yml"],
        ),
        _compile_github_actions,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_jenkins", technology="jenkins", title="Jenkinsfile Compiler",
            supported_formats=["groovy"], supported_strategies=["ci_jenkins"],
            supported_topologies=["single_vps", "kubernetes_cluster"], output_paths=["Jenkinsfile"],
        ),
        _compile_jenkins,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_gitlab_ci", technology="gitlab_ci", title="GitLab CI Compiler",
            supported_formats=["yaml"], supported_strategies=["ci_gitlab"],
            supported_topologies=["all"], output_paths=[".gitlab-ci.yml"],
        ),
        _compile_gitlab_ci,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_dockerfile", technology="docker", title="Dockerfile Compiler",
            supported_formats=["dockerfile"], supported_strategies=["pkg_container_image"],
            supported_topologies=["single_vps", "kubernetes_cluster", "split_managed"], output_paths=["Dockerfile"],
        ),
        _compile_dockerfile,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_compose", technology="docker_compose", title="Docker Compose Compiler",
            supported_formats=["yaml"], supported_strategies=["deploy_docker_compose"],
            supported_topologies=["single_vps", "existing_infrastructure"], output_paths=["compose.yaml"],
        ),
        _compile_compose,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_native_service", technology="nginx_systemd", title="Native systemd & Nginx Compiler",
            supported_formats=["ini", "nginx"], supported_strategies=["deploy_ssh_native"],
            supported_topologies=["single_vps", "existing_infrastructure"],
            output_paths=["deploy/systemd/mercurivops-app.service", "deploy/nginx/app.conf"],
        ),
        _compile_native_service,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_kubernetes", technology="kubernetes", title="Kubernetes Manifest Compiler",
            supported_formats=["yaml"], supported_strategies=["deploy_k8s_gitops"],
            supported_topologies=["kubernetes_cluster"], output_paths=["k8s/deployment.yaml", "k8s/service.yaml"],
        ),
        _compile_kubernetes,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_mage", technology="mage", title="Mage OSS DataOps/MLOps Pipeline Compiler",
            supported_formats=["yaml", "python", "text"],
            supported_strategies=["mage_pipeline", "mage_artifacts", "mage_governed_run"],
            supported_topologies=["data_pipeline", "mlops_pipeline"],
            output_paths=["pipelines/orders/metadata.yaml", "pipelines/orders/blocks/", "pipelines/orders/requirements.txt"],
            maturity_ceiling="A3_SCHEMA_VALIDATED",
        ),
        _compile_mage,
    )
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_tekton_unsupported", technology="tekton", title="Tekton Compiler (Unsupported)",
            supported_formats=["yaml"], supported_strategies=["ci_tekton"],
            supported=False, maturity_ceiling="A0_UNSUPPORTED",
        ),
        None,
    )
    return reg


def _discover_native_validators() -> list[NativeValidatorStatus]:
    out: list[NativeValidatorStatus] = []
    for tool_name in ("actionlint", "docker", "kubectl", "helm", "tofu"):
        found = shutil.which(tool_name)
        if found:
            out.append(NativeValidatorStatus(
                tool=tool_name, status="AVAILABLE_BUT_BLOCKED",
                note="Tool installed on host; not executed automatically to preserve M46 no-daemon/sandbox policy.",
            ))
        else:
            out.append(NativeValidatorStatus(
                tool=tool_name, status="NOT_INSTALLED",
                note="Native validation binary not installed.",
            ))
    return out


def _validate_python_syntax(content: str, input_hash: str) -> list[ArtifactValidationResult]:
    import ast

    try:
        ast.parse(content)
    except SyntaxError as exc:
        return [
            ArtifactValidationResult(validator_id="val_python_ast", scope="syntax", input_hash=input_hash,
                                     status="FAIL", diagnostics=[f"python_syntax_error:{exc.msg}"]),
            ArtifactValidationResult(validator_id="val_python_schema", scope="schema", input_hash=input_hash,
                                     status="NOT_APPLICABLE", limitations="Python AST-parsed only; runtime imports not executed."),
        ]
    return [
        ArtifactValidationResult(validator_id="val_python_ast", scope="syntax", input_hash=input_hash, status="PASS"),
        ArtifactValidationResult(validator_id="val_python_schema", scope="schema", input_hash=input_hash,
                                 status="NOT_APPLICABLE", limitations="Python AST-parsed only; runtime imports not executed."),
    ]


def _validate_mage_metadata(content: str, input_hash: str) -> list[ArtifactValidationResult]:
    try:
        doc = yaml.safe_load(content)
    except yaml.YAMLError:
        return [ArtifactValidationResult(validator_id="val_mage_semantic", scope="semantic", input_hash=input_hash,
                                         status="FAIL", diagnostics=["mage_metadata_unparseable"])]
    diags: list[str] = []
    blocks = doc.get("blocks") if isinstance(doc, dict) else None
    if not isinstance(blocks, list) or not blocks:
        diags.append("missing_blocks")
    else:
        uuids = [b.get("uuid") for b in blocks if isinstance(b, dict)]
        if any(not u for u in uuids):
            diags.append("missing_block_uuid")
        if len(uuids) != len(set(uuids)):
            diags.append("duplicate_block_uuid")
        uset = set(uuids)
        graph: dict[str, list[str]] = {u: [] for u in uuids if u}
        for b in blocks:
            if not isinstance(b, dict):
                continue
            for up in (b.get("upstream_blocks") or []):
                if up not in uset:
                    diags.append(f"missing_upstream:{b.get('uuid')}->{up}")
                else:
                    graph[b.get("uuid")].append(up)
        state: dict[str, int] = {}

        def dfs(node: str) -> bool:
            state[node] = 1
            for nxt in graph.get(node, []):
                if state.get(nxt) == 1:
                    return True
                if state.get(nxt, 0) == 0 and dfs(nxt):
                    return True
            state[node] = 2
            return False

        for u in uset:
            if state.get(u, 0) == 0 and dfs(u):
                diags.append("block_dependency_cycle")
                break
    return [ArtifactValidationResult(validator_id="val_mage_semantic", scope="semantic", input_hash=input_hash,
                                     status="FAIL" if diags else "PASS", diagnostics=diags)]


def _validate_artifact(art: ArtifactRecord, handoff: M46ArtifactHandoff, snapshot: ProjectIntelligenceSnapshot) -> ArtifactRecord:
    vals: list[ArtifactValidationResult] = []
    if art.artifact_format == "yaml":
        req_keys: tuple[str, ...] = ()
        if art.technology == "github_actions":
            req_keys = ("on", "jobs")
        elif art.technology == "gitlab_ci":
            req_keys = ("stages",)
        elif art.technology == "docker_compose":
            req_keys = ("services",)
        elif art.technology == "kubernetes":
            req_keys = ("apiVersion", "kind", "metadata")
        elif art.technology == "mage":
            req_keys = ("blocks",)
        vals.extend(_validate_yaml_syntax_and_schema(art.content, req_keys, art.proposed_sha256))
        if art.technology == "mage":
            vals.extend(_validate_mage_metadata(art.content, art.proposed_sha256))
    elif art.artifact_format == "python":
        vals.extend(_validate_python_syntax(art.content, art.proposed_sha256))
    else:
        vals.append(ArtifactValidationResult(
            validator_id="val_text_syntax", scope="syntax", input_hash=art.proposed_sha256,
            status="PASS" if art.content.strip() else "FAIL",
        ))
        vals.append(ArtifactValidationResult(
            validator_id="val_text_schema", scope="schema", input_hash=art.proposed_sha256,
            status="NOT_APPLICABLE", limitations=f"No formal schema validator for {art.artifact_format}.",
        ))

    # Semantic check
    sem_diags: list[str] = []
    if art.technology == "github_actions" and "production-approval" not in art.content and "PRESERVE" not in art.action:
        sem_diags.append("Missing production-approval environment gate.")
    if art.technology == "docker_compose" and "postgres" in " ".join(handoff.preserved_configs).lower() and "image: postgres" in art.content.lower():
        sem_diags.append("Compose attempts to create a new postgres container when existing database must be preserved.")
    vals.append(ArtifactValidationResult(
        validator_id="val_semantic", scope="semantic", input_hash=art.proposed_sha256,
        status="FAIL" if sem_diags else "PASS", diagnostics=sem_diags,
    ))

    sec_res = _validate_security_static(art)
    vals.append(sec_res)

    any_fail = any(v.status == "FAIL" for v in vals)
    if any_fail:
        mat: ArtifactMaturity = "A1_DRAFT"
    elif any(v.scope == "semantic" and v.status == "PASS" for v in vals):
        mat = "A4_SEMANTICALLY_VALIDATED"
    elif any(v.scope == "schema" and v.status == "PASS" for v in vals):
        mat = "A3_SCHEMA_VALIDATED"
    else:
        mat = "A2_SYNTAX_VALIDATED"

    return art.model_copy(update={"validations": vals, "maturity": mat})


def _cross_artifact_checks(artifacts: list[ArtifactRecord]) -> list[ArtifactValidationResult]:
    paths = {a.target_path for a in artifacts}
    joined = "\n".join(a.content for a in artifacts)
    diags: list[str] = []
    if ("compose.yaml" in paths or "docker-compose.yml" in paths) and "dockerfile: Dockerfile" in joined and "Dockerfile" not in paths:
        diags.append("Compose references Dockerfile, which is missing from the artifact bundle.")
    if "k8s/service.yaml" in paths and "k8s/deployment.yaml" not in paths:
        diags.append("Kubernetes Service present without Deployment manifest.")
    bundle_hash = _sha256(joined)
    return [ArtifactValidationResult(
        validator_id="val_cross_artifact", scope="cross_artifact", input_hash=bundle_hash,
        status="FAIL" if diags else "PASS", diagnostics=diags,
    )]


def compile_engineering_artifacts(
    profile: EngineeringRequirementsProfile,
    snapshot: ProjectIntelligenceSnapshot,
    arch_result: ArchitectureGenerationResult,
    pipe_result: PipelineGenerationResult,
    eval_result: CompatibilityEvaluationResult,
    *,
    request: ArtifactCompilationRequest,
    raw_texts: dict[str, str] | None = None,
    compiler_registry: ArtifactCompilerRegistry | None = None,
) -> ArtifactBundle:
    """Compile evaluated architecture & pipeline candidates into validated, preserve-first artifacts."""
    ws_ids = {
        request.workspace_id, profile.workspace_id, snapshot.workspace_id,
        arch_result.workspace_id, pipe_result.workspace_id, eval_result.workspace_id,
    }
    proj_ids = {
        request.project_id, profile.project_id, snapshot.project_id,
        arch_result.project_id, pipe_result.project_id, eval_result.project_id,
    }
    if len(ws_ids) != 1 or len(proj_ids) != 1:
        raise ValueError("Workspace or project identity mismatch across compilation inputs.")
    reg = compiler_registry or build_default_compiler_registry()
    texts = dict(raw_texts or {})
    handoff = export_m46_handoff(eval_result, request.candidate_id, arch_result, pipe_result)
    bundle_id = f"bundle_{uuid.uuid4().hex[:12]}"

    prohibited = {t.lower() for t in profile.prohibited_technologies}
    ci_strat = handoff.selected_strategies.get("ci_engine", "")
    pkg_strat = handoff.selected_strategies.get("packaging", "")
    dep_strat = handoff.selected_strategies.get("deploy", "")

    needed_compilers: list[str] = []
    unsupported_techs: list[str] = []

    if ci_strat == "github_actions":
        needed_compilers.append("comp_github_actions")
    elif ci_strat == "jenkins":
        needed_compilers.append("comp_jenkins")
    elif ci_strat == "gitlab_ci":
        needed_compilers.append("comp_gitlab_ci")
    elif ci_strat == "mage":
        needed_compilers.append("comp_mage")
    elif ci_strat:
        unsupported_techs.append(ci_strat)

    if pkg_strat == "pkg_container_image":
        if "docker" in prohibited:
            raise ValueError("Cannot compile Dockerfile when Docker is prohibited.")
        needed_compilers.append("comp_dockerfile")

    if dep_strat == "deploy_docker_compose":
        if "docker" in prohibited:
            raise ValueError("Cannot compile Compose when Docker is prohibited.")
        needed_compilers.append("comp_compose")
    elif dep_strat == "deploy_ssh_native":
        needed_compilers.append("comp_native_service")
    elif dep_strat == "deploy_k8s_gitops":
        if "kubernetes" in prohibited:
            raise ValueError("Cannot compile Kubernetes manifests when Kubernetes is prohibited.")
        needed_compilers.append("comp_kubernetes")

    builtin_ids = {
        "comp_github_actions", "comp_jenkins", "comp_gitlab_ci", "comp_dockerfile",
        "comp_compose", "comp_native_service", "comp_kubernetes", "comp_tekton_unsupported",
        "comp_mage", "comp_runbook",
    }
    active_strats = {s for s in (ci_strat, pkg_strat, dep_strat) if s}
    for cdef in reg.list_compilers():
        if cdef.compiler_id in builtin_ids or cdef.compiler_id in needed_compilers or not cdef.supported:
            continue
        if active_strats & set(cdef.supported_strategies):
            if cdef.technology.lower() in prohibited:
                raise ValueError(f"Cannot compile {cdef.technology} when {cdef.technology} is prohibited.")
            needed_compilers.append(cdef.compiler_id)

    raw_artifacts: list[ArtifactRecord] = []
    all_placeholders: list[ArtifactPlaceholder] = []
    decisions: list[ArtifactChangeDecision] = []

    for cid in needed_compilers:
        cdef, fn = reg.get(cid)
        if cdef is None or not cdef.supported or fn is None:
            unsupported_techs.append(cid)
            decisions.append(ArtifactChangeDecision(
                target_path="", technology=cdef.technology if cdef else cid, action="UNSUPPORTED",
                reason="No reviewed compiler implementation available.",
            ))
            continue
        arts, phs = fn(handoff, snapshot, texts, profile)
        for a in arts:
            validate_safe_artifact_path(a.target_path)
            validated = _validate_artifact(a, handoff, snapshot)
            raw_artifacts.append(validated)
            all_placeholders.extend(validated.placeholders)
            decisions.append(ArtifactChangeDecision(
                target_path=validated.target_path, technology=validated.technology,
                action=validated.action, reason=f"{validated.action} via {cdef.compiler_id} ({validated.maturity}).",
            ))
        all_placeholders.extend(phs)

    # Always generate concise deployment runbook referencing actual artifacts
    rb_path = validate_safe_artifact_path("docs/deployment.md")
    rb_lines = [
        f"# Deployment Runbook ({handoff.architecture_candidate_id})",
        "",
        f"- Pipeline: `{handoff.pipeline_candidate_id}` (`{ci_strat}` / `{dep_strat}`)",
        f"- Compatibility: `{handoff.technical_compatibility}` | Availability: `{handoff.operational_availability}`",
        "",
        "## Generated & Preserved Artifacts",
    ]
    for a in raw_artifacts:
        rb_lines.append(f"- `{a.target_path}` (`{a.action}`, `{a.maturity}`)")
    rb_content = "\n".join(rb_lines) + "\n"
    rb_art = _validate_artifact(
        ArtifactRecord(
            artifact_id="art_runbook", target_path=rb_path, artifact_format="markdown", technology="documentation",
            compiler_id="comp_runbook", compiler_version="1.0.0", action="CREATE",
            proposed_sha256=_sha256(rb_content), content=rb_content, diff=_build_diff(rb_path, None, rb_content),
            evidence_refs=[handoff.evaluation_id],
        ),
        handoff, snapshot,
    )
    raw_artifacts.append(rb_art)
    decisions.append(ArtifactChangeDecision(
        target_path=rb_path, technology="documentation", action="CREATE", reason="Deployment verification runbook.",
    ))

    cross_vals = _cross_artifact_checks(raw_artifacts)
    native_vals = _discover_native_validators()

    # Artifact-level end-to-end hard constraint trace
    c_trace: list[ArtifactConstraintTrace] = []
    all_content = "\n".join(a.content for a in raw_artifacts).lower()
    for p_tech in sorted(prohibited):
        violated = any(a.technology.lower() == p_tech for a in raw_artifacts) or (
            p_tech == "kubernetes" and any("k8s/" in a.target_path for a in raw_artifacts)
        )
        c_trace.append(ArtifactConstraintTrace(
            requirement_id=f"prohibit_{p_tech}", key="prohibited_technology", m42_m45_status="SATISFIED",
            artifact_status="VIOLATED" if violated else "SATISFIED",
            artifact_paths=[a.target_path for a in raw_artifacts if a.technology.lower() == p_tech],
            explanation=f"Compiled artifacts {'contain' if violated else 'exclude'} prohibited technology '{p_tech}'.",
            blocking=violated,
        ))
    if any("postgres" in p.lower() for p in handoff.preserved_configs):
        replaces_db = "image: postgres" in all_content
        c_trace.append(ArtifactConstraintTrace(
            requirement_id="preserve_existing_db", key="preserve_existing_db", m42_m45_status="SATISFIED",
            artifact_status="VIOLATED" if replaces_db else "SATISFIED",
            artifact_paths=[a.target_path for a in raw_artifacts],
            explanation="Existing PostgreSQL preserved via external DATABASE_URL reference." if not replaces_db else "Unauthorized replacement DB container detected.",
            blocking=replaces_db,
        ))

    any_blocking = (
        any(v.status == "FAIL" for a in raw_artifacts for v in a.validations)
        or any(v.status == "FAIL" for v in cross_vals)
        or any(t.blocking for t in c_trace)
    )
    dedup_phs = list({p.key: p for p in all_placeholders}.values())
    if any_blocking:
        status: Literal["COMPILED", "COMPILED_WITH_PLACEHOLDERS", "PARTIAL_UNSUPPORTED", "BLOCKED", "STALE"] = "BLOCKED"
        overall_mat: ArtifactMaturity = "A1_DRAFT"
    elif unsupported_techs:
        status = "PARTIAL_UNSUPPORTED"
        overall_mat = "A3_SCHEMA_VALIDATED"
    elif dedup_phs:
        status = "COMPILED_WITH_PLACEHOLDERS"
        overall_mat = "A4_SEMANTICALLY_VALIDATED"
    else:
        status = "COMPILED"
        overall_mat = "A4_SEMANTICALLY_VALIDATED"

    fp_payload = json.dumps({
        "arch": handoff.architecture_fingerprint,
        "pipe": handoff.pipeline_fingerprint,
        "req": handoff.requirements_revision,
        "arts": sorted((a.target_path, a.action, a.proposed_sha256) for a in raw_artifacts),
    }, sort_keys=True)
    bundle_fp = hashlib.sha256(fp_payload.encode("utf-8")).hexdigest()[:24]

    envelope = {
        "workspace_id": handoff.workspace_id,
        "project_id": handoff.project_id,
        "bundle_id": bundle_id,
        "bundle_fingerprint": bundle_fp,
        "requires_m40_approval": True,
        "targets": [
            {
                "path": a.target_path,
                "action": a.action,
                "expected_base_sha256": a.expected_base_sha256,
                "proposed_sha256": a.proposed_sha256,
            }
            for a in raw_artifacts if a.action in {"CREATE", "MODIFY"}
        ],
    }

    return ArtifactBundle(
        bundle_id=bundle_id,
        workspace_id=handoff.workspace_id,
        project_id=handoff.project_id,
        requirements_revision=handoff.requirements_revision,
        source_revision=handoff.source_revision,
        architecture_candidate_id=handoff.architecture_candidate_id,
        architecture_fingerprint=handoff.architecture_fingerprint,
        pipeline_candidate_id=handoff.pipeline_candidate_id,
        pipeline_fingerprint=handoff.pipeline_fingerprint,
        evaluation_id=handoff.evaluation_id,
        bundle_fingerprint=bundle_fp,
        status=status,
        plan=ArtifactCompilationPlan(
            plan_id=f"plan_{uuid.uuid4().hex[:8]}",
            decisions=decisions,
            unsupported_technologies=unsupported_techs,
        ),
        artifacts=raw_artifacts,
        placeholders=dedup_phs,
        constraint_trace=c_trace,
        cross_artifact_validations=cross_vals,
        native_validators=native_vals,
        overall_maturity=overall_mat,
        apply_governance_envelope=envelope,
    )


def export_safe_zip_bytes(bundle: ArtifactBundle) -> bytes:
    """Create a bounded, path-validated zip archive of the artifact bundle (never mutates source)."""
    if bundle.stale:
        raise ValueError("Cannot export a stale artifact bundle.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        seen: set[str] = set()
        for a in bundle.artifacts:
            safe = validate_safe_artifact_path(a.target_path)
            if safe in seen:
                raise ValueError(f"Duplicate target path '{safe}' in bundle export.")
            seen.add(safe)
            zf.writestr(safe, a.content)
        manifest = {
            "bundle_id": bundle.bundle_id,
            "bundle_fingerprint": bundle.bundle_fingerprint,
            "status": bundle.status,
            "overall_maturity": bundle.overall_maturity,
            "files": [{"path": a.target_path, "action": a.action, "sha256": a.proposed_sha256} for a in bundle.artifacts],
        }
        zf.writestr("compilation-manifest.json", json.dumps(manifest, indent=2))
    return buf.getvalue()


def invalidate_artifact_bundle(
    bundle: ArtifactBundle,
    *,
    current_requirements_revision: int | None = None,
    current_source_revision: str | None = None,
    evaluation_stale: bool = False,
) -> ArtifactBundle:
    reasons = list(bundle.stale_reasons)
    if evaluation_stale:
        reasons.append("Upstream compatibility evaluation is stale.")
    if current_requirements_revision is not None and bundle.requirements_revision != current_requirements_revision:
        reasons.append(f"Requirements revision changed ({bundle.requirements_revision} -> {current_requirements_revision}).")
    if current_source_revision is not None and bundle.source_revision != current_source_revision:
        reasons.append(f"Source snapshot changed ({bundle.source_revision} -> {current_source_revision}).")
    if not reasons:
        return bundle
    updated = bundle.model_copy(deep=True)
    updated.stale = True
    updated.stale_reasons = list(dict.fromkeys(reasons))
    updated.status = "STALE"
    return updated


def export_m47_handoff(
    bundle: ArtifactBundle,
    profile: EngineeringRequirementsProfile,
    pipe_result: PipelineGenerationResult,
) -> M47CostIntelligenceHandoff:
    """Export versioned M47 pricing and cost-intelligence handoff from a compiled non-stale bundle."""
    if bundle.stale or bundle.status in {"STALE", "BLOCKED"}:
        raise ValueError(f"Cannot export M47 handoff from bundle with status={bundle.status}.")
    pipe = next(
        (p for p in (pipe_result.eligible_candidates + pipe_result.conditional_candidates) if p.candidate_id == bundle.pipeline_candidate_id),
        None,
    )
    if pipe is None:
        raise ValueError(f"Paired pipeline '{bundle.pipeline_candidate_id}' not found.")

    return M47CostIntelligenceHandoff(
        bundle_id=bundle.bundle_id,
        bundle_fingerprint=bundle.bundle_fingerprint,
        workspace_id=bundle.workspace_id,
        project_id=bundle.project_id,
        requirements_revision=bundle.requirements_revision,
        architecture_candidate_id=bundle.architecture_candidate_id,
        pipeline_candidate_id=bundle.pipeline_candidate_id,
        ci_engine=pipe.ci_engine,
        runner_environment=pipe.runner_environment,
        deployment_targets=[s.execution_environment for s in pipe.stages if s.logical_role == "deploy"],
        existing_resources=pipe.preserved_configs,
        new_resources=[a.target_path for a in bundle.artifacts if a.action == "CREATE"],
        database_requirements=[p for p in pipe.preserved_configs if "postgres" in p.lower() or "db" in p.lower()],
        budget=profile.normalized_budget.model_dump(mode="json"),
        unknown_usage_quantities=["CI runner minutes/month", "Egress bandwidth GB/month", "Host RAM/CPU utilization"],
        evidence_refs=[a.target_path for a in bundle.artifacts],
    )
