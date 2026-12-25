import hashlib
import json

from sqlalchemy import select

from foundation.cloud import generate_k8s_gitops, generate_opentofu
from foundation.github import MANIFESTS
from foundation.intelligence import detect_stack, suggest_ci_workflow
from foundation.phase3_ops import (
    review_iac_and_drift,
    triage_and_fix_ci,
    troubleshoot_k8s_gitops,
)
from foundation.sandbox import validate_in_sandbox
from foundation.security_scan import scan_documents
from foundation.store import PlanResult

REVIEW_STEPS = (
    {"id": "inventory", "title": "Inventory indexed build and workflow files", "depends_on": []},
    {"id": "review", "title": "Record CI coverage and validation gaps", "depends_on": ["inventory"]},
)
READINESS_STEPS = (
    {"id": "inventory", "title": "Inventory indexed files, manifests, and workflows", "depends_on": []},
    {"id": "dependencies", "title": "Inspect dependency manifests and container configs", "depends_on": ["inventory"]},
    {"id": "readiness", "title": "Assess production readiness and verification gaps", "depends_on": ["dependencies"]},
)
CI_GENERATE_STEPS = (
    {"id": "inventory", "title": "Detect technology stack and existing workflows", "depends_on": []},
    {"id": "generate_workflow", "title": "Draft GitHub Actions CI workflow", "depends_on": ["inventory"]},
    {"id": "validate_sandbox", "title": "Validate workflow and code in isolated sandbox", "depends_on": ["generate_workflow"]},
)
SECURITY_AUDIT_STEPS = (
    {"id": "inventory", "title": "Inventory repository surfaces", "depends_on": []},
    {"id": "security_scan", "title": "Run DevSecOps secret, workflow, and container scan", "depends_on": ["inventory"]},
)
GITOPS_DEPLOY_STEPS = (
    {"id": "inventory", "title": "Inspect stack and deployment topology", "depends_on": []},
    {"id": "generate_gitops", "title": "Generate Kubernetes, Argo CD, and OpenTofu GitOps manifests", "depends_on": ["inventory"]},
    {"id": "validate_sandbox", "title": "Dry-run and validate GitOps manifests in isolated sandbox", "depends_on": ["generate_gitops"]},
)
CI_AUTOFIX_STEPS = (
    {"id": "inventory", "title": "Inventory workflows and build manifests", "depends_on": []},
    {"id": "triage_and_patch", "title": "Diagnose CI issues and prepare workflow fix", "depends_on": ["inventory"]},
    {"id": "validate_sandbox", "title": "Validate CI fix in isolated sandbox", "depends_on": ["triage_and_patch"]},
)
IAC_REVIEW_STEPS = (
    {"id": "inventory", "title": "Inventory OpenTofu/Terraform files", "depends_on": []},
    {"id": "iac_risk_drift", "title": "Score IaC security risks and environment drift", "depends_on": ["inventory"]},
)
K8S_REMEDIATE_STEPS = (
    {"id": "inventory", "title": "Inventory Kubernetes & GitOps manifests", "depends_on": []},
    {"id": "k8s_triage_patch", "title": "Diagnose workload faults and prepare GitOps fix", "depends_on": ["inventory"]},
    {"id": "validate_sandbox", "title": "Validate GitOps remediation in isolated sandbox", "depends_on": ["k8s_triage_patch"]},
)

POLICY_VERSION = "ci-review-1"
READINESS_POLICY_VERSION = "repo-readiness-1"
CI_GENERATE_POLICY_VERSION = "ci-generate-1"
SECURITY_AUDIT_POLICY_VERSION = "security-audit-1"
GITOPS_DEPLOY_POLICY_VERSION = "gitops-deploy-1"
CI_AUTOFIX_POLICY_VERSION = "ci-autofix-1"
IAC_REVIEW_POLICY_VERSION = "iac-review-1"
K8S_REMEDIATE_POLICY_VERSION = "k8s-remediate-1"
CHAT_PLAN_POLICY_VERSION = "chat-plan-1"
APPROVAL_TTL = 900


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint(payload):
    return hashlib.sha256(payload.encode()).hexdigest()


def steps_for(policy_version):
    return {
        READINESS_POLICY_VERSION: READINESS_STEPS,
        CI_GENERATE_POLICY_VERSION: CI_GENERATE_STEPS,
        SECURITY_AUDIT_POLICY_VERSION: SECURITY_AUDIT_STEPS,
        GITOPS_DEPLOY_POLICY_VERSION: GITOPS_DEPLOY_STEPS,
        CI_AUTOFIX_POLICY_VERSION: CI_AUTOFIX_STEPS,
        IAC_REVIEW_POLICY_VERSION: IAC_REVIEW_STEPS,
        K8S_REMEDIATE_POLICY_VERSION: K8S_REMEDIATE_STEPS,
    }.get(policy_version, REVIEW_STEPS)


def draft(plan_id, workspace, repo, question, plan_type="ci_review", *,
          project_id=None, evidence_revision=None, repository_github_id=None):
    if plan_type == "readiness_audit":
        policy_version, steps, risk = READINESS_POLICY_VERSION, READINESS_STEPS, "low"
    elif plan_type == "ci_generate":
        policy_version, steps, risk = CI_GENERATE_POLICY_VERSION, CI_GENERATE_STEPS, "medium"
    elif plan_type == "security_audit":
        policy_version, steps, risk = SECURITY_AUDIT_POLICY_VERSION, SECURITY_AUDIT_STEPS, "low"
    elif plan_type == "gitops_deploy":
        policy_version, steps, risk = GITOPS_DEPLOY_POLICY_VERSION, GITOPS_DEPLOY_STEPS, "medium"
    elif plan_type == "ci_autofix":
        policy_version, steps, risk = CI_AUTOFIX_POLICY_VERSION, CI_AUTOFIX_STEPS, "medium"
    elif plan_type == "iac_review":
        policy_version, steps, risk = IAC_REVIEW_POLICY_VERSION, IAC_REVIEW_STEPS, "low"
    elif plan_type == "k8s_remediate":
        policy_version, steps, risk = K8S_REMEDIATE_POLICY_VERSION, K8S_REMEDIATE_STEPS, "medium"
    else:
        policy_version, steps, risk = POLICY_VERSION, REVIEW_STEPS, "low"
    payload = {
        "plan_id": plan_id,
        "revision": 1,
        "workspace_id": workspace,
        "repository_id": repo.id,
        "repository": repo.name,
        "base_commit": repo.commit,
        "index_epoch": repo.head_epoch,
        "objective": question,
        "risk": risk,
        "policy_version": policy_version,
        "steps": steps,
    }
    if project_id is not None:
        payload["project_id"] = project_id
    if evidence_revision is not None:
        payload["evidence_revision"] = evidence_revision
    if repository_github_id is not None:
        payload["repository_github_id"] = repository_github_id
    return canonical(payload)


def chat_plan_payload(plan_id, workspace, repo, recorded, *, project_id, evidence_revision, from_snapshot):
    """Bind a plan recorded in a chat run to one repository commit so a person can approve it."""
    return canonical({
        "plan_id": plan_id,
        "revision": 1,
        "workspace_id": workspace,
        "repository_id": repo.id,
        "repository": repo.name,
        "base_commit": repo.commit,
        "index_epoch": repo.head_epoch,
        "objective": str(recorded.get("summary") or ""),
        "risk": str(recorded.get("requested_risk_level") or "R2"),
        "policy_version": CHAT_PLAN_POLICY_VERSION,
        "steps": recorded.get("steps") or [],
        "acceptance_criteria": recorded.get("acceptance_criteria") or [],
        "source_references": recorded.get("source_references") or [],
        "chat_digest": recorded["digest"],
        "project_id": project_id,
        "evidence_revision": evidence_revision,
        "from_project_snapshot": bool(from_snapshot),
    })


def uses_project_snapshot(proposed):
    """The plan was written from a project's own snapshot, not from the repository file index.

    The live head is checked at approval and `index_epoch` catches any later push.
    """
    return (proposed.get("policy_version") == CHAT_PLAN_POLICY_VERSION
            and proposed.get("from_project_snapshot") is True)


def matches_policy(plan, repo):
    proposed = json.loads(plan.payload)
    pv = proposed.get("policy_version", POLICY_VERSION)
    if pv == CHAT_PLAN_POLICY_VERSION:
        return (
            not repo.revoked
            and (not repo.needs_index or uses_project_snapshot(proposed))
            and repo.commit == proposed["base_commit"]
            and repo.head_epoch == proposed["index_epoch"]
            and plan.revision == 1
            and fingerprint(plan.payload) == plan.digest
        )
    plan_type = {
        READINESS_POLICY_VERSION: "readiness_audit",
        CI_GENERATE_POLICY_VERSION: "ci_generate",
        SECURITY_AUDIT_POLICY_VERSION: "security_audit",
        GITOPS_DEPLOY_POLICY_VERSION: "gitops_deploy",
        CI_AUTOFIX_POLICY_VERSION: "ci_autofix",
        IAC_REVIEW_POLICY_VERSION: "iac_review",
        K8S_REMEDIATE_POLICY_VERSION: "k8s_remediate",
    }.get(pv, "ci_review")
    extra = {}
    for key in ("project_id", "evidence_revision", "repository_github_id"):
        if key in proposed:
            extra[key] = proposed[key]
    return (
        not repo.revoked
        and not repo.needs_index
        and repo.commit == proposed["base_commit"]
        and plan.revision == 1
        and fingerprint(plan.payload) == plan.digest
        and plan.payload == draft(
            plan.id, plan.workspace_id, repo, proposed["objective"],
            plan_type=plan_type, **extra,
        )
    )


def execute_step(position, documents, partial, previous, policy_version=POLICY_VERSION):
    docs = list(documents)
    if position == 0:
        paths = sorted(doc.path for doc in docs)
        stack = detect_stack(docs)
        return {
            "step": "inventory",
            "indexed_files": len(paths),
            "partial": partial,
            "workflows": stack["workflows"],
            "manifests": [path for path in paths if path.rsplit("/", 1)[-1] in MANIFESTS],
            "stack": stack,
            "paths": paths,
        }

    if policy_version == SECURITY_AUDIT_POLICY_VERSION:
        scan = scan_documents(docs)
        return {
            "step": "security_scan",
            "verdict": scan["verdict"],
            "summary": scan["summary"],
            "findings": scan["findings"],
            "finding": (
                "No secret, workflow, or container security issues were detected in the bounded index."
                if not scan["findings"] else
                f"Detected {scan['summary']['total']} security finding(s) "
                f"({scan['summary']['high']} high, {scan['summary']['medium']} medium, {scan['summary']['low']} low)."
            ),
            "coverage": "partial" if previous.get("partial", partial) else "bounded",
        }

    if policy_version == IAC_REVIEW_POLICY_VERSION:
        res = review_iac_and_drift(docs)
        return {
            "step": "iac_risk_drift",
            "verdict": "PASS" if not res["risks"] else "PARTIAL",
            "finding": f"IaC risk score: {res['risk_score']} ({len(res['risks'])} finding(s)).",
            "risks": res["risks"],
            "coverage": "partial" if previous.get("partial", partial) else "bounded",
        }

    if policy_version == CI_AUTOFIX_POLICY_VERSION:
        if position == 1:
            res = triage_and_fix_ci(docs)
            return {
                "step": "triage_and_patch",
                "proposed_files": res["proposed_files"],
                "finding": " ".join(res["findings"]),
                "coverage": "partial" if previous.get("partial", partial) else "bounded",
            }
        proposed = previous.get("proposed_files") or {}
        sbx = validate_in_sandbox(docs, proposed_files=proposed)
        return {
            "step": "validate_sandbox",
            "proposed_files": proposed,
            "sandbox": sbx,
            "verdict": sbx["verdict"],
            "finding": "CI fix validated in isolated sandbox; ready for Git PR." if proposed else "No workflow patch required.",
            "coverage": "partial" if partial else "bounded",
        }

    if policy_version == K8S_REMEDIATE_POLICY_VERSION:
        if position == 1:
            res = troubleshoot_k8s_gitops(docs)
            return {
                "step": "k8s_triage_patch",
                "proposed_files": res["proposed_files"],
                "finding": " ".join(res["findings"]),
                "coverage": "partial" if previous.get("partial", partial) else "bounded",
            }
        proposed = previous.get("proposed_files") or {}
        sbx = validate_in_sandbox(docs, proposed_files=proposed)
        return {
            "step": "validate_sandbox",
            "proposed_files": proposed,
            "sandbox": sbx,
            "verdict": sbx["verdict"],
            "finding": "Kubernetes GitOps remediation validated in isolated sandbox." if proposed else "No manifest patch required.",
            "coverage": "partial" if partial else "bounded",
        }

    if policy_version == GITOPS_DEPLOY_POLICY_VERSION:
        if position == 1:
            stack = previous.get("stack") or detect_stack(docs)
            repo_slug = (stack.get("manifests") or ["app"])[0].split("/")[0].replace(".", "-") or "mercurivops-app"
            k8s_files = generate_k8s_gitops(repo_slug, f"ghcr.io/lab/{repo_slug}:latest", "staging")
            hcl = generate_opentofu("aws", repo_slug, "us-east-1", f"ghcr.io/lab/{repo_slug}:latest", "staging")
            proposed = {**k8s_files, "infra/tofu/main.tf": hcl}
            return {
                "step": "generate_gitops",
                "proposed_files": proposed,
                "finding": "Generated GitOps Kubernetes, Argo CD, and OpenTofu manifests for PR review.",
                "coverage": "partial" if previous.get("partial", partial) else "bounded",
            }
        proposed = previous.get("proposed_files") or {}
        sbx = validate_in_sandbox(docs, proposed_files=proposed)
        return {
            "step": "validate_sandbox",
            "proposed_files": proposed,
            "sandbox": sbx,
            "verdict": sbx["verdict"],
            "finding": "GitOps manifests validated in isolated sandbox; ready for Git PR.",
            "coverage": "partial" if partial else "bounded",
        }

    if policy_version == CI_GENERATE_POLICY_VERSION:
        if position == 1:
            stack = previous.get("stack") or detect_stack(docs)
            workflow_yaml = suggest_ci_workflow(stack)
            return {
                "step": "generate_workflow",
                "proposed_files": {".github/workflows/ci.yml": workflow_yaml},
                "finding": "Generated technology-specific GitHub Actions workflow (.github/workflows/ci.yml).",
                "coverage": "partial" if previous.get("partial", partial) else "bounded",
            }
        proposed = previous.get("proposed_files") or {}
        sbx = validate_in_sandbox(docs, proposed_files=proposed)
        return {
            "step": "validate_sandbox",
            "proposed_files": proposed,
            "sandbox": sbx,
            "verdict": sbx["verdict"],
            "finding": (
                "Isolated sandbox validation passed for generated workflow and indexed code."
                if sbx["verdict"] == "PASS" else
                "Sandbox validation reported one or more failed checks."
            ),
            "coverage": "partial" if partial else "bounded",
        }

    if policy_version == READINESS_POLICY_VERSION:
        if position == 1:
            manifests = previous.get("manifests", [])
            has_container = any(p.endswith("Dockerfile") or "compose" in p.lower() for p in previous.get("paths", []))
            has_tests = any("test" in p.lower() for p in previous.get("paths", []))
            return {
                "step": "dependencies",
                "manifests": manifests,
                "has_container": has_container,
                "has_tests": has_tests,
                "workflows": previous.get("workflows", []),
                "partial": previous.get("partial", partial),
            }
        workflows = previous.get("workflows", [])
        gaps = []
        if not workflows:
            gaps.append("Missing .github/workflows/* CI pipeline")
        if not previous.get("has_container"):
            gaps.append("No Dockerfile or Compose configuration indexed")
        if not previous.get("has_tests"):
            gaps.append("No test files detected in indexed snapshot")
        return {
            "step": "readiness",
            "workflow_evidence": workflows,
            "manifests": previous.get("manifests", []),
            "verdict": "PASS" if not gaps and not previous.get("partial") else "PARTIAL",
            "finding": (
                "All baseline CI, container, and test artifacts were observed in the indexed snapshot."
                if not gaps else
                "Readiness gaps detected: " + "; ".join(gaps) + "."
            ),
            "coverage": "partial" if previous.get("partial") else "bounded",
        }

    workflows = previous["workflows"]
    return {
        "step": "review",
        "workflow_evidence": workflows,
        "finding": (
            "Workflow files were found in the indexed snapshot. Check their triggers, jobs, permissions, "
            "and required checks before proposing a change."
            if workflows else
            "No workflow files were found in the indexed snapshot. Check repository coverage before proposing CI."
        ),
        "coverage": "partial" if previous["partial"] else "bounded",
    }


def serialize(db, plan):
    rows = db.scalars(select(PlanResult).where(PlanResult.plan_id == plan.id).order_by(PlanResult.position))
    return {
        **json.loads(plan.payload),
        "digest": plan.digest,
        "status": plan.status,
        "next_step": plan.next_step,
        "expires_at": plan.approved_at + APPROVAL_TTL if plan.approved_at is not None else None,
        "results": [json.loads(row.result) for row in rows],
    }
