from __future__ import annotations

import ast
import hashlib
import json
import re
from typing import Any

from pydantic import BaseModel, Field

SENSITIVE_NAMES = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519", "credentials.json"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")
EXCLUDED_SEGMENTS = {"node_modules", ".venv", ".venv-agent", "__pycache__", ".next", ".git"}


class ParsedSymbol(BaseModel):
    name: str
    kind: str  # module | class | function | route | export
    path: str
    line_start: int
    line_end: int
    detection_method: str = "parsed"


class FileRecord(BaseModel):
    path: str
    sha256: str
    size_bytes: int
    language: str = "other"
    kind: str = "source"  # source | manifest | container | compose | ci | iac | kubernetes | docs
    symbols: list[ParsedSymbol] = Field(default_factory=list)
    imports: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    ports: list[int] = Field(default_factory=list)
    env_vars: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProjectIntelligenceSnapshot(BaseModel):
    project_id: str
    workspace_id: str
    revision: str
    dirty_tree: bool = False
    files: dict[str, FileRecord] = Field(default_factory=dict)
    graph_nodes: list[dict[str, Any]] = Field(default_factory=list)
    graph_edges: list[dict[str, Any]] = Field(default_factory=list)
    consistency_findings: list[dict[str, Any]] = Field(default_factory=list)
    stats: dict[str, int] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)


def _is_excluded(path: str) -> bool:
    parts = [p.lower() for p in path.replace("\\", "/").split("/") if p]
    if any(p in EXCLUDED_SEGMENTS for p in parts):
        return True
    name = parts[-1] if parts else ""
    return name in SENSITIVE_NAMES or name.startswith(".env.") or name.endswith(SENSITIVE_SUFFIXES)


def _parse_python(path: str, text: str) -> tuple[list[ParsedSymbol], list[str], list[int], list[str]]:
    symbols: list[ParsedSymbol] = []
    imports: list[str] = []
    ports: list[int] = []
    env_vars = sorted(set(re.findall(r"os\.(?:getenv|environ\.get)\([\"']([A-Z][A-Z0-9_]{2,})[\"']", text)))
    for m in re.finditer(r"(?:port\s*=\s*|--port[\"'\s,]+)(\d{2,5})", text):
        ports.append(int(m.group(1)))
    try:
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module.split(".")[0])
            elif isinstance(node, ast.ClassDef):
                symbols.append(ParsedSymbol(name=node.name, kind="class", path=path, line_start=node.lineno, line_end=getattr(node, "end_lineno", node.lineno)))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append(ParsedSymbol(name=node.name, kind="function", path=path, line_start=node.lineno, line_end=getattr(node, "end_lineno", node.lineno)))
    except SyntaxError:
        pass
    return symbols[:50], sorted(set(imports))[:30], sorted(set(ports)), env_vars[:20]


def _parse_file(path: str, text: str, sha: str, size_bytes: int) -> FileRecord:
    low = path.lower().replace("\\", "/")
    symbols: list[ParsedSymbol] = []
    imports: list[str] = []
    deps: list[str] = []
    ports: list[int] = []
    env_vars: list[str] = []
    meta: dict[str, Any] = {}
    lang = "other"
    kind = "source"

    if low.endswith(".py"):
        lang = "python"
        symbols, imports, ports, env_vars = _parse_python(path, text)
    elif low.endswith((".ts", ".tsx", ".js", ".jsx")):
        lang = "typescript" if low.endswith((".ts", ".tsx")) else "javascript"
        imports = sorted(set(re.findall(r"""from\s+["']([^"']+)["']""", text)))[:30]
        env_vars = sorted(set(re.findall(r"process\.env\.([A-Z][A-Z0-9_]{2,})", text)))[:20]
        for idx, line in enumerate(text.splitlines(), 1):
            m = re.match(r"\s*export\s+(?:async\s+)?(?:function|class|const)\s+([A-Za-z0-9_]+)", line)
            if m:
                symbols.append(ParsedSymbol(name=m.group(1), kind="export", path=path, line_start=idx, line_end=idx))
    elif low.endswith("package.json"):
        lang = "javascript"
        kind = "manifest"
        try:
            pkg = json.loads(text)
            deps = sorted(list((pkg.get("dependencies") or {}).keys()) + list((pkg.get("devDependencies") or {}).keys()))
            meta["scripts"] = pkg.get("scripts") or {}
            meta["name"] = pkg.get("name", "")
        except ValueError:
            pass
    elif low.endswith(("requirements.txt", "requirements-phase1.txt")) or low.endswith("pyproject.toml"):
        lang = "python"
        kind = "manifest"
        if low.endswith(".txt"):
            for line in text.splitlines():
                clean = line.strip().split("#")[0].strip()
                if clean and not clean.startswith("-"):
                    deps.append(re.split(r"[<>=!~\[]", clean)[0].strip())
        else:
            deps = re.findall(r"""["']([a-zA-Z0-9_-]+)(?:[><=!~][^"']*)?["']""", text)[:30]
    elif low.endswith("go.mod"):
        lang = "go"
        kind = "manifest"
        deps = re.findall(r"^\s*([^\s/]+/[^\s]+)\s+v", text, re.MULTILINE)[:30]
    elif low.endswith("cargo.toml"):
        lang = "rust"
        kind = "manifest"
    elif low.endswith("dockerfile") or "/dockerfile" in low:
        kind = "container"
        from_m = re.findall(r"(?im)^FROM\s+([^\s]+)", text)
        ports = [int(p) for p in re.findall(r"(?im)^EXPOSE\s+(\d{2,5})", text)]
        meta["base_images"] = from_m
        meta["has_non_root_user"] = bool(re.search(r"(?im)^USER\s+(?!root\b)\S+", text))
    elif "docker-compose" in low or low.endswith("compose.yaml") or low.endswith("compose.yml"):
        kind = "compose"
        services = re.findall(r"(?m)^  ([a-zA-Z0-9_-]+):\s*$", text)
        ports = [int(p) for p in re.findall(r"""["']?(\d{2,5}):\d{2,5}["']?""", text)]
        meta["services"] = services
        meta["build_contexts"] = re.findall(r"(?m)^\s+context:\s*([^\s]+)", text)
        meta["dockerfiles"] = re.findall(r"(?m)^\s+dockerfile:\s*([^\s]+)", text)
    elif low.startswith(".github/workflows/") and low.endswith((".yml", ".yaml")):
        kind = "ci"
        meta["ci_engine"] = "github_actions"
        meta["runs"] = [r.strip() for r in re.findall(r"(?m)^\s*-?\s*run:\s*(.+)$", text)]
        meta["python_versions"] = re.findall(r"""python-version:\s*["']?([0-9.]+)["']?""", text)
        meta["referenced_dockerfiles"] = re.findall(r"(?:file:\s*|-f\s+)([^\s]*Dockerfile[^\s]*)", text)
    elif low.endswith("jenkinsfile"):
        kind = "ci"
        meta["ci_engine"] = "jenkins"
        meta["stages"] = re.findall(r"""stage\(["']([^"']+)["']\)""", text)
    elif low.endswith(".gitlab-ci.yml"):
        kind = "ci"
        meta["ci_engine"] = "gitlab_ci"
    elif low.endswith((".tf", ".tofu")):
        kind = "iac"
        meta["resources"] = [f"{t}.{n}" for t, n in re.findall(r"""resource\s+"([^"]+)"\s+"([^"]+)\"""", text)]
        meta["providers"] = re.findall(r"""provider\s+"([^"]+)\"""", text)
    elif "kind: deployment" in text.lower() or "kind: service" in text.lower():
        kind = "kubernetes"
        ports = [int(p) for p in re.findall(r"(?:containerPort|port):\s*(\d{2,5})", text)]
        meta["images"] = re.findall(r"image:\s*([^\s]+)", text)
        meta["k8s_kinds"] = re.findall(r"kind:\s*([^\s]+)", text)
    elif low.endswith(".md"):
        kind = "docs"

    return FileRecord(
        path=path,
        sha256=sha,
        size_bytes=size_bytes,
        language=lang,
        kind=kind,
        symbols=symbols,
        imports=imports,
        dependencies=deps[:40],
        ports=sorted(set(ports)),
        env_vars=env_vars,
        metadata=meta,
    )


class IncrementalProjectIndexer:
    """Revision-aware incremental repository indexer with bounded parsing limits."""

    def __init__(self, *, max_files: int = 500, max_file_bytes: int = 65536) -> None:
        self.max_files = max_files
        self.max_file_bytes = max_file_bytes

    def index(
        self,
        docs: list[Any],
        *,
        project_id: str,
        workspace_id: str,
        revision: str = "HEAD",
        dirty_tree: bool = False,
        prior_snapshot: ProjectIntelligenceSnapshot | None = None,
    ) -> ProjectIntelligenceSnapshot:
        prior_files = prior_snapshot.files if prior_snapshot else {}
        next_files: dict[str, FileRecord] = {}
        total_discovered = len(docs or [])
        omitted_by_limit = max(0, total_discovered - self.max_files)
        excluded_count = 0
        truncated_bytes = 0
        added = modified = unchanged = 0

        for d in (docs or [])[: self.max_files]:
            path = str(getattr(d, "path", ""))
            if not path or _is_excluded(path):
                excluded_count += 1
                continue
            raw_text = str(getattr(d, "text", ""))
            if len(raw_text) > self.max_file_bytes:
                truncated_bytes += 1
            text = raw_text[: self.max_file_bytes]
            raw = text.encode("utf-8", errors="replace")
            sha = hashlib.sha256(raw).hexdigest()

            prev = prior_files.get(path)
            if prev and prev.sha256 == sha:
                next_files[path] = prev
                unchanged += 1
            else:
                if prev:
                    modified += 1
                else:
                    added += 1
                next_files[path] = _parse_file(path, text, sha, len(raw))

        removed = len([p for p in prior_files if p not in next_files])
        incomplete = omitted_by_limit > 0 or truncated_bytes > 0
        limitations = ["Static AST/manifest/config parsing only; dynamic runtime code is not executed."]
        if omitted_by_limit > 0:
            limitations.append(f"Incomplete index: {omitted_by_limit} files omitted due to max_files={self.max_files}.")
        if truncated_bytes > 0:
            limitations.append(f"{truncated_bytes} files truncated at max_file_bytes={self.max_file_bytes}.")
        return ProjectIntelligenceSnapshot(
            project_id=project_id,
            workspace_id=workspace_id,
            revision=revision,
            dirty_tree=dirty_tree,
            files=next_files,
            stats={
                "files_discovered": total_discovered,
                "total_files": len(next_files),
                "files_excluded": excluded_count,
                "files_truncated_bytes": truncated_bytes,
                "files_omitted_by_limit": omitted_by_limit,
                "incomplete_analysis": int(incomplete),
                "added": added,
                "modified": modified,
                "removed": removed,
                "unchanged": unchanged,
                "reparsed": added + modified,
                "reused": unchanged,
            },
            limitations=limitations,
        )
