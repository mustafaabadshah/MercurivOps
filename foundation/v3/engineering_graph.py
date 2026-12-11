from __future__ import annotations

import json
import re
from typing import Any

from foundation.v3.incremental_indexer import ProjectIntelligenceSnapshot


def build_engineering_graph(snapshot: ProjectIntelligenceSnapshot) -> ProjectIntelligenceSnapshot:
    """Populate engineering graph nodes, provenance-backed edges, and consistency findings."""
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    def add_node(node_id: str, kind: str, label: str, source_path: str) -> None:
        if node_id not in nodes:
            nodes[node_id] = {
                "id": node_id,
                "kind": kind,
                "label": label,
                "source_path": source_path,
                "revision": snapshot.revision,
            }

    def add_edge(src: str, rel: str, dst: str, source_path: str, method: str = "parsed") -> None:
        edges.append({
            "source": src,
            "relation": rel,
            "target": dst,
            "source_path": source_path,
            "revision": snapshot.revision,
            "detection_method": method,
        })

    file_paths = set(snapshot.files.keys())

    for path, frec in snapshot.files.items():
        low = path.lower()
        deps_low = {d.lower() for d in frec.dependencies}
        imps_low = {i.lower() for i in frec.imports}

        if frec.kind == "manifest" and ("fastapi" in deps_low or "uvicorn" in deps_low or "flask" in deps_low):
            add_node("service:backend", "service", "Backend API", path)
            add_edge("service:backend", "SERVICE_DEFINED_IN", path, path)
        if frec.kind == "manifest" and ("next" in deps_low or "react" in deps_low):
            add_node("service:frontend", "service", "Frontend Web", path)
            add_edge("service:frontend", "SERVICE_DEFINED_IN", path, path)

        if frec.language == "python" and ("fastapi" in imps_low or "uvicorn" in imps_low):
            add_node("service:backend", "service", "Backend API", path)
            add_edge("service:backend", "SERVICE_DEFINED_IN", path, path)
        if "psycopg" in deps_low or "sqlalchemy" in deps_low or "pg" in deps_low:
            add_node("db:postgresql", "database", "PostgreSQL", path)
            target_svc = "service:backend" if "service:backend" in nodes else path
            add_edge(target_svc, "USES_DATABASE", "db:postgresql", path, "inferred")
        if "redis" in deps_low or "redis" in imps_low:
            add_node("cache:redis", "cache", "Redis", path)
            target_svc = "service:backend" if "service:backend" in nodes else path
            add_edge(target_svc, "USES_DATABASE", "cache:redis", path, "inferred")

        if frec.kind == "container":
            cid = f"container:{path}"
            add_node(cid, "container", path, path)
            if "service:backend" in nodes or "python" in " ".join(frec.metadata.get("base_images", [])).lower():
                add_edge("service:backend", "PACKAGED_BY", cid, path, "inferred")
        elif frec.kind == "compose":
            add_node(f"compose:{path}", "compose", path, path)
            for svc in frec.metadata.get("services", []):
                sid = f"service:{svc}"
                add_node(sid, "service", svc, path)
                add_edge(sid, "DEPLOYED_BY", f"compose:{path}", path)
                if "postgres" in svc.lower():
                    add_node("db:postgresql", "database", "PostgreSQL", path)
                    add_edge(sid, "USES_DATABASE", "db:postgresql", path)
                if "redis" in svc.lower():
                    add_node("cache:redis", "cache", "Redis", path)
                    add_edge(sid, "USES_DATABASE", "cache:redis", path)
        elif frec.kind == "ci":
            pid = f"pipeline:{path}"
            add_node(pid, "pipeline", frec.metadata.get("ci_engine", "ci"), path)
            for svc_id in [nid for nid, n in nodes.items() if n["kind"] == "service"]:
                add_edge(svc_id, "BUILDS_WITH", pid, path, "inferred")
        elif frec.kind == "iac":
            for res in frec.metadata.get("resources", []):
                rid = f"iac:{res}"
                add_node(rid, "iac_resource", res, path)
                add_edge(f"file:{path}", "PROVISIONS_RESOURCE", rid, path)
        elif frec.kind == "kubernetes":
            kid = f"k8s:{path}"
            add_node(kid, "kubernetes", path, path)
            for svc_id in [nid for nid, n in nodes.items() if n["kind"] == "service"]:
                add_edge(svc_id, "DEPLOYED_BY", kid, path, "inferred")

        for port in frec.ports:
            pnode = f"port:{port}"
            add_node(pnode, "port", f"Port {port}", path)
            add_edge(f"file:{path}", "EXPOSES_PORT", pnode, path)

        if low.endswith(".py") and low.startswith("tests/"):
            add_edge("service:backend", "TESTED_BY", path, path, "inferred")

    snapshot.graph_nodes = list(nodes.values())[:500]
    snapshot.graph_edges = edges[:1000]
    snapshot.consistency_findings = run_consistency_checks(snapshot, file_paths=file_paths)
    return snapshot


def run_consistency_checks(
    snapshot: ProjectIntelligenceSnapshot,
    *,
    file_paths: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Detect evidence-backed cross-configuration inconsistencies."""
    paths = file_paths if file_paths is not None else set(snapshot.files.keys())
    findings: list[dict[str, Any]] = []

    docker_ports: dict[str, list[int]] = {}
    compose_ports: dict[str, list[int]] = {}
    docker_py_versions: dict[str, str] = {}
    ci_py_versions: dict[str, list[str]] = {}
    pkg_scripts: dict[str, dict[str, str]] = {}

    for path, frec in snapshot.files.items():
        if frec.kind == "container":
            if frec.ports:
                docker_ports[path] = frec.ports
            for img in frec.metadata.get("base_images", []):
                m = re.search(r"python:(\d+\.\d+)", img.lower())
                if m:
                    docker_py_versions[path] = m.group(1)
        elif frec.kind == "compose":
            if frec.ports:
                compose_ports[path] = frec.ports
            for df in frec.metadata.get("dockerfiles", []):
                if df not in paths and not any(p.endswith(df.lstrip("./")) for p in paths):
                    findings.append({
                        "severity": "confirmed_defect",
                        "category": "compose_missing_dockerfile",
                        "message": f"Compose file references Dockerfile '{df}' which was not found in snapshot.",
                        "evidence_path": path,
                        "revision": snapshot.revision,
                    })
        elif frec.kind == "ci":
            if frec.metadata.get("python_versions"):
                ci_py_versions[path] = frec.metadata["python_versions"]
            for df in frec.metadata.get("referenced_dockerfiles", []):
                if df not in paths and not any(p.endswith(df.lstrip("./")) for p in paths):
                    findings.append({
                        "severity": "confirmed_defect",
                        "category": "ci_missing_dockerfile",
                        "message": f"CI workflow references Dockerfile '{df}' which was not found in snapshot.",
                        "evidence_path": path,
                        "revision": snapshot.revision,
                    })
        elif frec.kind == "manifest" and path.lower().endswith("package.json"):
            pkg_scripts[path] = frec.metadata.get("scripts") or {}

    if docker_ports and compose_ports:
        d_set = {p for ps in docker_ports.values() for p in ps}
        c_set = {p for ps in compose_ports.values() for p in ps}
        if d_set and c_set and d_set.isdisjoint(c_set):
            findings.append({
                "severity": "likely_inconsistency",
                "category": "port_mismatch",
                "message": f"Dockerfile EXPOSE ports {sorted(d_set)} do not match Compose published ports {sorted(c_set)}.",
                "evidence_path": next(iter(docker_ports.keys())),
                "revision": snapshot.revision,
            })

    if docker_py_versions and ci_py_versions:
        d_vers = set(docker_py_versions.values())
        c_vers = {v for vs in ci_py_versions.values() for v in vs}
        if d_vers and c_vers and d_vers.isdisjoint(c_vers):
            findings.append({
                "severity": "potential_compatibility_issue",
                "category": "python_version_mismatch",
                "message": f"Dockerfile Python {sorted(d_vers)} differs from CI workflow python-version {sorted(c_vers)}.",
                "evidence_path": next(iter(ci_py_versions.keys())),
                "revision": snapshot.revision,
            })

    for ci_path, frec in snapshot.files.items():
        if frec.kind == "ci" and pkg_scripts:
            runs = " ".join(frec.metadata.get("runs", []))
            if "npm test" in runs:
                all_scripts = {k for s in pkg_scripts.values() for k in s}
                if "test" not in all_scripts:
                    findings.append({
                        "severity": "confirmed_defect",
                        "category": "missing_npm_script",
                        "message": "CI runs 'npm test' but package.json has no 'test' script.",
                        "evidence_path": ci_path,
                        "revision": snapshot.revision,
                    })

    return findings


def query_engineering_graph(
    snapshot: ProjectIntelligenceSnapshot,
    *,
    relation: str | None = None,
    target: str | None = None,
) -> list[dict[str, Any]]:
    out = []
    for edge in snapshot.graph_edges:
        if relation and edge["relation"] != relation:
            continue
        if target and target.lower() not in edge["target"].lower() and target.lower() not in edge["source"].lower():
            continue
        out.append(edge)
    return out


def analyze_change_impact(
    snapshot: ProjectIntelligenceSnapshot,
    *,
    target_paths: list[str] | None = None,
    target_port: int | None = None,
) -> dict[str, Any]:
    affected_files: set[str] = set(target_paths or [])
    affected_services: set[str] = set()
    reasons: list[str] = []

    if target_port is not None:
        pnode = f"port:{target_port}"
        for edge in snapshot.graph_edges:
            if edge["target"] == pnode:
                affected_files.add(edge["source_path"])
                reasons.append(f"{edge['source_path']} exposes/maps port {target_port}")

    for path in list(affected_files):
        frec = snapshot.files.get(path)
        if not frec:
            continue
        if frec.kind in {"container", "compose", "kubernetes"}:
            for n in snapshot.graph_nodes:
                if n["kind"] in {"service", "pipeline"}:
                    affected_services.add(n["label"])

    for edge in snapshot.graph_edges:
        if edge["source_path"] in affected_files or edge["target"] in affected_files:
            affected_files.add(edge["source_path"])
            if edge["target"].startswith("service:"):
                affected_services.add(edge["target"])

    return {
        "project_id": snapshot.project_id,
        "revision": snapshot.revision,
        "affected_files": sorted(affected_files),
        "affected_services": sorted(affected_services),
        "reasons": reasons,
        "recommended_validations": ["Run consistency checks", "Run unit/integration tests", "Validate container/CI configs"],
    }


def hybrid_search(
    snapshot: ProjectIntelligenceSnapshot,
    query: str,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    terms = [t for t in re.findall(r"[a-zA-Z0-9_.-]{2,}", query.lower())]
    scored: list[tuple[int, dict[str, Any]]] = []

    for path, frec in snapshot.files.items():
        score = 0
        reasons = []
        low_path = path.lower()
        sym_names = [s.name.lower() for s in frec.symbols]
        dep_names = [d.lower() for d in frec.dependencies]
        imp_names = [i.lower() for i in frec.imports]
        meta_text = json.dumps(frec.metadata).lower() if frec.metadata else ""
        port_strs = [str(p) for p in frec.ports]
        for t in terms:
            if t in low_path:
                score += 4
                reasons.append(f"path:{t}")
            if any(t in s for s in sym_names):
                score += 3
                reasons.append(f"symbol:{t}")
            if any(t in d for d in dep_names):
                score += 2
                reasons.append(f"dep:{t}")
            if any(t in i for i in imp_names):
                score += 2
                reasons.append(f"import:{t}")
            if t in meta_text:
                score += 2
                reasons.append(f"meta:{t}")
            if t in port_strs:
                score += 2
                reasons.append(f"port:{t}")
            if t == frec.kind or t == frec.language:
                score += 2
                reasons.append(f"kind:{t}")
        if score > 0:
            scored.append((
                score,
                {
                    "path": path,
                    "revision": snapshot.revision,
                    "sha256": frec.sha256[:16],
                    "language": frec.language,
                    "kind": frec.kind,
                    "symbols": [s.name for s in frec.symbols[:8]],
                    "ports": frec.ports,
                    "score": score,
                    "retrieval_method": "lexical_ast_graph_hybrid",
                    "reasons": sorted(set(reasons)),
                },
            ))

    scored.sort(key=lambda item: (-item[0], item[1]["path"]))
    return [item[1] for item in scored[:limit]]
