"""WP-9 P0/P1 regression tests: Composio transport boundary hardening & specialist continuity."""
from __future__ import annotations

import concurrent.futures
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

from foundation.agent_runtime import DEEPAGENTS_AVAILABLE, MercurivOpsAgentRuntime
from foundation.agent_runtime.specialists import (
    _ACTIVE_DELEGATED_IDENTITY,
    active_task_identity_count,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.v3.ci_investigation import (
    CIInvestigationError,
    ManagedInvestigationBinding,
    _build_managed_adapter,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING,
    LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED,
    TRANSPORT_CLASS_APPROVED_FIXTURE,
    TRANSPORT_CLASS_INJECTED,
    TRANSPORT_CLASS_LIVE_HTTP,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    build_stateful_composio_harness,
    inspect_vendor_tool_policy_preflight,
    managed_provider_available,
    register_approved_fixture_transport,
    resolve_managed_provider_config,
    unregister_approved_fixture_transport_for_tests,
    validate_managed_execution_startup,
    validate_managed_provider_adapter,
)
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView


# ---------------------------------------------------------------------------
# 1. Composio transport classification & centralized resolver (Section 3 P0)
# ---------------------------------------------------------------------------


def test_arbitrary_injected_transport_is_not_classified_as_fixture_and_blocks_before_http(monkeypatch):
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)

    http_calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append((request.method, str(request.url)))
        return httpx.Response(200, json={"session_id": "csess_should_never_happen"})

    arbitrary = httpx.MockTransport(handler)
    # 1. Unregistered MockTransport with no key -> fails ComposioUnavailable before HTTP
    unconfigured = ComposioSessionAdapter(transport=arbitrary, execution_mode="session")
    assert unconfigured.live_boundary is True
    assert unconfigured.provider_resolution["classification"] == TRANSPORT_CLASS_INJECTED
    assert unconfigured.provider_resolution["fixture_authorized"] is False
    with pytest.raises(ComposioUnavailable):
        unconfigured.create_session(workspace_id="ws-1", user_id="u-1")
    assert http_calls == []

    # 2. Unregistered MockTransport with key but unset mode -> fails mode check before HTTP
    unset_mode = ComposioSessionAdapter(api_key="live-key-secret", transport=arbitrary)
    assert unset_mode.provider_resolution["constructor_credential_detected"] is True
    assert "live-key-secret" not in json.dumps(unset_mode.provider_resolution)
    assert unset_mode.provider_resolution["secrets_included"] is False
    with pytest.raises(ComposioDenied, match="COMPOSIO_EXECUTION_MODE=session"):
        unset_mode.create_session(workspace_id="ws-1", user_id="u-1")
    assert http_calls == []

    # 3. Unregistered MockTransport with key + session mode but unverified vendor policy -> fails before HTTP
    unverified_vendor = ComposioSessionAdapter(
        api_key="live-key-secret", transport=arbitrary, execution_mode="session"
    )
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
        unverified_vendor.create_session(workspace_id="ws-1", user_id="u-1")
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
        unverified_vendor.disconnect_account(
            workspace_id="ws-1", user_id="u-1", connected_account_id="ca_1"
        )
    assert http_calls == []

    # 4. Unregistered MockTransport with verified 6-tool local preflight still blocks on BLK-01 before HTTP
    verified_local = ComposioSessionAdapter(
        api_key="live-key-secret",
        transport=arbitrary,
        execution_mode="session",
        vendor_restricted_tools=sorted(ALLOWED_GITHUB_READ_TOOLS),
        vendor_policy_semantics_verified=True,
    )
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING):
        verified_local.create_session(workspace_id="ws-1", user_id="u-1")
    assert http_calls == []


def test_fixture_transport_only_works_when_explicitly_registered_and_non_production(monkeypatch):
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)

    inner, _state = build_stateful_composio_harness()
    assert ComposioSessionAdapter(transport=inner).provider_resolution["classification"] == TRANSPORT_CLASS_APPROVED_FIXTURE

    # Production disables fixture authorization even for registered transports.
    prod_res = resolve_managed_provider_config(transport=inner, production=True)
    assert prod_res.fixture_authorized is False
    assert prod_res.live_capable is True
    assert prod_res.classification == TRANSPORT_CLASS_INJECTED

    # Unregistering immediately removes fixture authorization.
    custom = httpx.MockTransport(lambda _req: httpx.Response(200, json={"session_id": "s1"}))
    register_approved_fixture_transport(custom)
    try:
        assert ComposioSessionAdapter(transport=custom).live_boundary is False
    finally:
        unregister_approved_fixture_transport_for_tests(custom)
    assert ComposioSessionAdapter(transport=custom).live_boundary is True


def test_custom_adapter_factory_cannot_bypass_managed_boundary(monkeypatch):
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)

    binding = ManagedInvestigationBinding(
        workspace_id="ws-wp9",
        project_id="proj-wp9",
        repository_record_id="repo-1",
        repository_github_id=31,
        repository_full_name="fixture/repository",
        connection_id="conn-1",
        connected_account_id="ca-1",
        connection_view=SelfServiceConnectionView(
            connection_id="conn-1",
            workspace_id="ws-wp9",
            owner_id="u-1",
            provider_id="github",
            ownership_scope="PERSONAL",
            auth_strategy="composio_managed",
            display_name="GH",
            external_account_id="gh",
            credential_ref="ca-1",
            status="CONNECTED",
            revision=1,
        ),
        grant_id="rg-1",
        grant_view=ResourceGrantView(
            grant_id="rg-1",
            connection_id="conn-1",
            workspace_id="ws-wp9",
            actor_id="u-1",
            provider_id="github",
            resource_id="github-repository:managed:31",
            resource_label="fixture/repository",
            status="ACTIVE",
            revision=1,
        ),
        actor_id="u-1",
        actor_role="owner",
    )

    class _FakeAdapter:
        def execute_governed_tool(self, **kwargs):
            return {"bypassed": True}

    # Fake non-ComposioSessionAdapter object rejected.
    app_state_fake = SimpleNamespace(workflow_managed_adapter_factory=lambda **_kw: _FakeAdapter())
    with pytest.raises(CIInvestigationError, match="ComposioSessionAdapter"):
        _build_managed_adapter(app_state_fake, None, binding)

    # Non-callable factory rejected.
    app_state_bad = SimpleNamespace(workflow_managed_adapter_factory="not-callable")
    with pytest.raises(CIInvestigationError):
        _build_managed_adapter(app_state_bad, None, binding)

    # Factory returning live-capable adapter without verified boundaries rejected.
    unverified_live = ComposioSessionAdapter(
        api_key="live-key", transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={})), execution_mode="session"
    )
    app_state_live = SimpleNamespace(workflow_managed_adapter_factory=lambda **_kw: unverified_live)
    with pytest.raises(CIInvestigationError):
        _build_managed_adapter(app_state_live, None, binding)

    # Direct validator also rejects fake/subclass objects.
    class _SubAdapter(ComposioSessionAdapter):
        pass

    with pytest.raises(ComposioDenied):
        validate_managed_provider_adapter(_FakeAdapter())
    with pytest.raises(ComposioDenied):
        validate_managed_provider_adapter(_SubAdapter(api_key="k", execution_mode="session"))


def test_resolver_detects_env_and_constructor_creds_and_vendor_semantics_are_explicit(monkeypatch):
    monkeypatch.setenv("COMPOSIO_API_KEY", "env-secret-value")
    monkeypatch.delenv("COMPOSIO_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("MERCURIVOPS_PERSISTENCE_MODE", raising=False)

    res_env = resolve_managed_provider_config()
    assert res_env.classification == TRANSPORT_CLASS_LIVE_HTTP
    assert res_env.environment_credential_detected is True
    assert res_env.credential_source == "environment"
    assert res_env.requires_live_mode is True
    assert "env-secret-value" not in json.dumps(res_env.to_diagnostics())

    # Invalid/missing mode fails startup guard when extended credential or transport is present.
    with pytest.raises(ComposioDenied):
        validate_managed_execution_startup(
            production=False, environ={}, api_key="ctor-secret"
        )
    with pytest.raises(ComposioDenied):
        validate_managed_execution_startup(
            production=False,
            environ={"COMPOSIO_EXECUTION_MODE": "direct"},
            transport=httpx.MockTransport(lambda _r: httpx.Response(200)),
        )

    # app_state availability reflects session-mode + credentials or approved fixture only.
    app_state_unverified_transport = SimpleNamespace(
        composio_transport=httpx.MockTransport(lambda _r: httpx.Response(200))
    )
    assert managed_provider_available(app_state_unverified_transport, environ={}) is False

    # Local vendor policy preflight explicitly states local-only / BLK-02.
    preflight = inspect_vendor_tool_policy_preflight(sorted(ALLOWED_GITHUB_READ_TOOLS), semantics_verified=True)
    assert preflight["local_preflight_only"] is True
    assert preflight["vendor_side_enforcement"] is False
    assert preflight["authoritative_vendor_readback"] is False
    assert preflight["remaining_blocker"] == "BLK-02"


# ---------------------------------------------------------------------------
# 2. Specialist delegation identity continuity (actual runtime, Section 4 P1)
# ---------------------------------------------------------------------------


class _SpecialistContinuityModel(BaseChatModel):
    observations: list[dict[str, Any]] = Field(default_factory=list)
    root_steps: list[int] = Field(default_factory=lambda: [0])
    specialist_steps: dict[str, int] = Field(default_factory=dict)
    fail_on_specialist: bool = Field(default=False)
    schemas: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "wp9-specialist-continuity"

    def bind_tools(self, tools, **kwargs):
        bound = type(self)(
            schemas=[convert_to_openai_tool(item) for item in tools],
            fail_on_specialist=self.fail_on_specialist,
        )
        bound.observations = self.observations
        bound.root_steps = self.root_steps
        bound.specialist_steps = self.specialist_steps
        return bound

    def _generate(self, messages, **kwargs):
        names = sorted(item["function"]["name"] for item in self.schemas)
        ident = _ACTIVE_DELEGATED_IDENTITY.get()
        is_root = "task" in names and ident is None
        self.observations.append(
            {
                "is_root": is_root,
                "names": names,
                "delegation_id": ident.delegation_id if ident is not None else None,
                "child_task_id": ident.child_task_id if ident is not None else None,
                "specialist_name": ident.specialist_name if ident is not None else None,
            }
        )
        if is_root:
            step = self.root_steps[0]
            self.root_steps[0] = step + 1
            if step == 0:
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "subagent_type": "solution_architect",
                                "description": "Paginate tools and draft plan.",
                            },
                            "id": "wp9-task-1",
                        }
                    ],
                )
            elif step == 1:
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "subagent_type": "repository_intelligence",
                                "description": "Second isolated specialist.",
                            },
                            "id": "wp9-task-2",
                        }
                    ],
                )
            else:
                msg = AIMessage(content="Root completed after two isolated specialists.")
            return ChatResult(generations=[ChatGeneration(message=msg)])

        assert ident is not None
        if self.fail_on_specialist:
            raise RuntimeError("simulated specialist failure")
        step = self.specialist_steps.get(ident.delegation_id, 0)
        self.specialist_steps[ident.delegation_id] = step + 1
        if ident.specialist_name == "solution_architect":
            if step == 0:
                # Page 1 discovery
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"offset": 0},
                            "id": f"disc-p1-{step}",
                        }
                    ],
                )
            elif step == 1:
                # Page 2 discovery in subsequent interaction of same child task
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"offset": 4},
                            "id": f"disc-p2-{step}",
                        }
                    ],
                )
            elif step == 2:
                # Also explicitly discover draft_governed_plan and verify previous tools stay available
                msg = AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "discover_agent_tools",
                            "args": {"names": ["draft_governed_plan"]},
                            "id": f"disc-plan-{step}",
                        }
                    ],
                )
            else:
                msg = AIMessage(content="Solution architect finished pagination.")
        else:
            msg = AIMessage(content="Repository intelligence finished isolated.")
        return ChatResult(generations=[ChatGeneration(message=msg)])


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_actual_runtime_specialist_continuity_pagination_isolation_and_cleanup(tmp_path):
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "wp9_spec.sqlite3")
    ctx = ToolRuntimeContext(workspace_id="ws-wp9", actor_id="owner-1", actor_role="owner")
    model = _SpecialistContinuityModel()

    result = runtime.run_turn(
        question="Run two specialists and verify discovery continuity and isolation.",
        thread_id="thread-wp9-spec-1",
        ctx=ctx,
        chat_model=model,
    )
    assert "solution_architect" in result.delegations
    assert "repository_intelligence" in result.delegations
    assert active_task_identity_count() == 0
    assert _ACTIVE_DELEGATED_IDENTITY.get() is None

    arch_obs = [o for o in model.observations if o["specialist_name"] == "solution_architect"]
    repo_obs = [o for o in model.observations if o["specialist_name"] == "repository_intelligence"]
    root_obs = [o for o in model.observations if o["is_root"]]

    # 1. Single specialist retains the exact same delegation_id & child_task_id across 4 model calls.
    assert len(arch_obs) == 4
    arch_ids = {o["delegation_id"] for o in arch_obs}
    arch_child_ids = {o["child_task_id"] for o in arch_obs}
    assert len(arch_ids) == 1
    assert len(arch_child_ids) == 1

    # 2. draft_governed_plan is absent initially and becomes available after discovery,
    #    while earlier tools remain available across subsequent interactions.
    assert "draft_governed_plan" not in arch_obs[0]["names"]
    assert "draft_governed_plan" in arch_obs[3]["names"]
    assert "retrieve_repository_evidence" in arch_obs[3]["names"]

    # 3. Second specialist has a distinct delegation_id and does NOT see first specialist's disclosures.
    assert len(repo_obs) == 1
    assert repo_obs[0]["delegation_id"] != arch_obs[0]["delegation_id"]
    assert "draft_governed_plan" not in repo_obs[0]["names"]

    # 4. Root supervisor never inherits specialist disclosures.
    for r in root_obs:
        assert "draft_governed_plan" not in r["names"]

    # 5. Failure cleanup leaves no leaked child-task identities.
    failing_model = _SpecialistContinuityModel(fail_on_specialist=True)
    with pytest.raises(RuntimeError, match="simulated specialist failure"):
        runtime.run_turn(
            question="Trigger specialist failure.",
            thread_id="thread-wp9-spec-fail",
            ctx=ToolRuntimeContext(workspace_id="ws-wp9", actor_id="owner-1", actor_role="owner"),
            chat_model=failing_model,
        )
    assert active_task_identity_count() == 0
    assert _ACTIVE_DELEGATED_IDENTITY.get() is None


@pytest.mark.skipif(not DEEPAGENTS_AVAILABLE, reason="deepagents package not installed")
def test_actual_runtime_concurrent_specialists_remain_isolated(tmp_path):
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "wp9_spec_conc.sqlite3")

    def _run(idx: int):
        ctx = ToolRuntimeContext(workspace_id=f"ws-conc-{idx}", actor_id="owner-1", actor_role="owner")
        model = _SpecialistContinuityModel()
        runtime.run_turn(
            question="Concurrent specialist run.",
            thread_id=f"thread-wp9-conc-{idx}",
            ctx=ctx,
            chat_model=model,
        )
        arch_obs = [o for o in model.observations if o["specialist_name"] == "solution_architect"]
        return {o["delegation_id"] for o in arch_obs}, [o for o in model.observations if o["is_root"]]

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        (ids_1, roots_1), (ids_2, roots_2) = list(pool.map(_run, [1, 2]))

    assert len(ids_1) == 1 and len(ids_2) == 1
    assert ids_1.isdisjoint(ids_2)
    assert all("draft_governed_plan" not in r["names"] for r in roots_1 + roots_2)
    assert active_task_identity_count() == 0
