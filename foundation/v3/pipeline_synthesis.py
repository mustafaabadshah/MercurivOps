from __future__ import annotations

import itertools

from pydantic import BaseModel, Field

from foundation.v3.project_context import ProjectConstraints

CI_OPTIONS = ("github_actions", "jenkins", "gitlab_ci")
INFRA_OPTIONS = ("existing_infra", "opentofu", "provider_managed")
DEPLOY_OPTIONS = ("ssh", "provider_api", "gitops")
RUNTIME_OPTIONS = ("vps", "managed_containers", "kubernetes")

COMPLEXITY_SCORE = {
    "vps": 1,
    "managed_containers": 2,
    "kubernetes": 4,
    "github_actions": 1,
    "gitlab_ci": 2,
    "jenkins": 3,
    "existing_infra": 1,
    "provider_managed": 2,
    "opentofu": 3,
    "ssh": 1,
    "provider_api": 2,
    "gitops": 3,
}


class PipelineCandidate(BaseModel):
    candidate_id: str
    ci: str
    infrastructure: str
    deployment: str
    runtime: str
    complexity: str
    relative_cost_tier: str
    nodes: list[dict[str, str]]
    edges: list[tuple[str, str]]
    rationale: str
    score: int


class PipelineSynthesisResult(BaseModel):
    raw_combinations: int
    feasible_count: int
    rejected_count: int
    candidates: list[PipelineCandidate] = Field(default_factory=list)
    rejected_reasons_sample: list[str] = Field(default_factory=list)


class PipelineSynthesizer:
    """Deterministic constraint-aware pipeline graph enumerator and ranker."""

    @staticmethod
    def _is_compatible(ci: str, infra: str, deploy: str, runtime: str, constraints: ProjectConstraints) -> str | None:
        if deploy == "gitops" and runtime != "kubernetes":
            return f"gitops deployment requires kubernetes runtime (not {runtime})"
        if runtime == "kubernetes" and deploy == "ssh":
            return "direct ssh deployment is incompatible with declarative kubernetes runtime"
        if runtime == "managed_containers" and deploy == "ssh":
            return "ssh deployment is incompatible with managed_containers PaaS/ECS"
        if runtime == "vps" and infra == "provider_managed" and deploy == "provider_api":
            return "vps runtime uses existing_infra or opentofu with ssh, not provider_api"
        if constraints.require_kubernetes and runtime != "kubernetes":
            return f"hard constraint require_kubernetes excludes {runtime}"
        if not constraints.allow_kubernetes and runtime == "kubernetes":
            return "hard constraint allow_kubernetes=False excludes kubernetes"
        if not constraints.allow_self_hosted and (ci == "jenkins" or runtime == "vps"):
            return f"hard constraint allow_self_hosted=False excludes {ci}/{runtime}"
        return None

    def synthesize(
        self,
        *,
        constraints: ProjectConstraints | None = None,
        has_docker: bool = True,
        existing_ci_engines: set[str] | None = None,
        is_static_frontend_only: bool = False,
    ) -> PipelineSynthesisResult:
        c = constraints or ProjectConstraints()
        raw_total = len(CI_OPTIONS) * len(INFRA_OPTIONS) * len(DEPLOY_OPTIONS) * len(RUNTIME_OPTIONS)
        seen: set[tuple[str, str, str, str]] = set()
        candidates: list[PipelineCandidate] = []
        rejected_sample: list[str] = []
        rejected_count = 0

        for ci, infra, deploy, runtime in itertools.product(CI_OPTIONS, INFRA_OPTIONS, DEPLOY_OPTIONS, RUNTIME_OPTIONS):
            reason = self._is_compatible(ci, infra, deploy, runtime, c)
            if not reason and is_static_frontend_only and runtime == "kubernetes":
                reason = "static frontend does not require kubernetes orchestration"
            if reason:
                rejected_count += 1
                if len(rejected_sample) < 8:
                    rejected_sample.append(f"{ci}+{infra}+{deploy}+{runtime}: {reason}")
                continue
            key = (ci, infra, deploy, runtime)
            if key in seen:
                continue
            seen.add(key)

            comp_val = COMPLEXITY_SCORE[ci] + COMPLEXITY_SCORE[infra] + COMPLEXITY_SCORE[deploy] + COMPLEXITY_SCORE[runtime]
            complexity = "low" if comp_val <= 6 else ("medium" if comp_val <= 9 else "high")
            cost_tier = "low" if runtime == "vps" and ci != "jenkins" else ("medium" if runtime != "kubernetes" else "high")

            # Lower score is better for small/cost-conscious teams; preserve existing CI when detected
            rank_score = comp_val
            if existing_ci_engines and ci in existing_ci_engines:
                rank_score -= 3
            elif c.prefer_managed and ci == "github_actions":
                rank_score -= 1
            if c.budget_sensitivity == "cost_conscious" and runtime == "kubernetes":
                rank_score += 2
            if not has_docker and runtime == "managed_containers":
                rank_score += 1

            nodes = [
                {"id": "source", "stage": "source_control", "tech": "git"},
                {"id": "ci", "stage": "ci", "tech": ci},
                {"id": "infra", "stage": "infrastructure", "tech": infra},
                {"id": "deploy", "stage": "deployment", "tech": deploy},
                {"id": "runtime", "stage": "runtime", "tech": runtime},
                {"id": "verify", "stage": "verification", "tech": "independent_verifier"},
            ]
            edges = [("source", "ci"), ("ci", "infra"), ("infra", "deploy"), ("deploy", "runtime"), ("runtime", "verify")]
            rationale = (
                f"{ci} + {infra} + {deploy} -> {runtime} "
                f"(complexity={complexity}, cost_tier={cost_tier}, docker_present={has_docker})"
            )
            candidates.append(
                PipelineCandidate(
                    candidate_id=f"{ci}_{infra}_{deploy}_{runtime}",
                    ci=ci,
                    infrastructure=infra,
                    deployment=deploy,
                    runtime=runtime,
                    complexity=complexity,
                    relative_cost_tier=cost_tier,
                    nodes=nodes,
                    edges=edges,
                    rationale=rationale,
                    score=rank_score,
                )
            )

        candidates.sort(key=lambda item: (item.score, item.candidate_id))
        return PipelineSynthesisResult(
            raw_combinations=raw_total,
            feasible_count=len(candidates),
            rejected_count=rejected_count,
            candidates=candidates,
            rejected_reasons_sample=rejected_sample,
        )
