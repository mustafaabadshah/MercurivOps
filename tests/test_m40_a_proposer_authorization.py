"""M40-A proposer resolution and separate proposal vs live-provider authorization tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from foundation.store import (
    Base,
    Member,
    Project,
    Workspace,
    WorkspaceModel,
    WorkspaceProviderKey,
)
from foundation.v3.workflow_proposer import (
    OFFLINE_DETERMINISTIC_MODEL,
    OFFLINE_SCRIPTED_MODEL,
    OfflineDeterministicProposer,
    OfflineScriptedFixtureProposer,
    ProposerAuthorizationError,
    WorkflowConfigurationError,
    WorkflowProposerConfig,
    evaluate_proposer_authorization,
    make_workflow_proposer_factory,
)


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Workspace(id="ws_1", organization_id="org_1", name="Workspace 1"),
                Workspace(id="ws_2", organization_id="org_1", name="Workspace 2"),
                Project(
                    id="proj_1",
                    workspace_id="ws_1",
                    name="Project 1",
                    constraints_json="{}",
                    active_source_id=None,
                    created_at=1,
                    updated_at=1,
                ),
                Project(
                    id="proj_2",
                    workspace_id="ws_2",
                    name="Project 2",
                    constraints_json="{}",
                    active_source_id=None,
                    created_at=1,
                    updated_at=1,
                ),
                Member(workspace_id="ws_1", user_id="owner_1", role="owner", status="ACTIVE"),
                Member(workspace_id="ws_1", user_id="member_1", role="member", status="INACTIVE"),
                Member(workspace_id="ws_2", user_id="other_owner", role="owner", status="ACTIVE"),
            ]
        )
        session.commit()
        yield session
    engine.dispose()


def _offline_config(mode: str = "offline_deterministic") -> WorkflowProposerConfig:
    return WorkflowProposerConfig(mode=mode)


def _live_config(**overrides) -> WorkflowProposerConfig:
    base = dict(
        mode="live",
        live_provider="openai",
        live_model="gpt-4o-mini",
        live_max_cost_usd=0.25,
        live_verified_zero_cost=False,
        operator_live_enabled=True,
    )
    base.update(overrides)
    return WorkflowProposerConfig(**base)


def test_offline_proposal_permission_is_separate_from_live_authorization(db):
    decision = evaluate_proposer_authorization(
        db,
        workspace_id="ws_1",
        project_id="proj_1",
        actor_id="owner_1",
        actor_role="owner",
        mode="offline_deterministic",
        config=_offline_config(),
    )
    assert decision["proposal_permission"]["allowed"] is True
    assert decision["proposal_permission"]["offline_only"] is True
    assert decision["proposal_permission"]["reason"] == "PROPOSAL_PERMISSION_GRANTED_OFFLINE"
    live = decision["live_provider_authorization"]
    assert live["allowed"] is False
    assert live["requested"] is False
    assert live["reason"] == "LIVE_MODEL_NOT_REQUESTED"
    assert live["live_calls"] is False
    assert decision["_resolved_key"] is None


def test_membership_offline_allowed_for_active_member_but_live_denied(db):
    db.add(Member(workspace_id="ws_1", user_id="active_member", role="member", status="ACTIVE"))
    db.commit()
    decision = evaluate_proposer_authorization(
        db,
        workspace_id="ws_1",
        project_id="proj_1",
        actor_id="active_member",
        actor_role="member",
        mode="live",
        config=_live_config(),
    )
    assert decision["proposal_permission"]["allowed"] is True
    assert decision["live_provider_authorization"]["allowed"] is False
    assert decision["live_provider_authorization"]["reason"] == "LIVE_MODEL_WORKSPACE_BYOK_NOT_CONFIGURED"


def test_non_member_non_human_spoofed_role_and_cross_workspace_denied(db):
    for actor_id, actor_role, reason in [
        ("stranger", "owner", "WORKSPACE_MEMBERSHIP_REQUIRED"),
        ("model", "owner", "NON_HUMAN_ACTOR_DENIED"),
        ("agent:planner", "owner", "NON_HUMAN_ACTOR_DENIED"),
        ("owner_1", "member", "WORKSPACE_MEMBERSHIP_REQUIRED"),
        ("owner_1", "superadmin", "WORKSPACE_MEMBERSHIP_REQUIRED"),
        ("member_1", "member", "WORKSPACE_MEMBERSHIP_REQUIRED"),  # INACTIVE membership
        ("other_owner", "owner", "WORKSPACE_MEMBERSHIP_REQUIRED"),
    ]:
        decision = evaluate_proposer_authorization(
            db,
            workspace_id="ws_1",
            project_id="proj_1",
            actor_id=actor_id,
            actor_role=actor_role,
            mode="offline_deterministic",
            config=_offline_config(),
        )
        assert decision["proposal_permission"]["allowed"] is False, actor_id
        assert decision["proposal_permission"]["reason"] == reason, actor_id
        assert decision["live_provider_authorization"]["allowed"] is False, actor_id

    cross_project = evaluate_proposer_authorization(
        db,
        workspace_id="ws_1",
        project_id="proj_2",
        actor_id="owner_1",
        actor_role="owner",
        mode="offline_deterministic",
        config=_offline_config(),
    )
    assert cross_project["proposal_permission"]["allowed"] is False


def test_live_authorization_requires_every_separate_gate(db):
    def check(config, cred_resolver=None, expected="LIVE_MODEL_NOT_ENABLED"):
        decision = evaluate_proposer_authorization(
            db,
            workspace_id="ws_1",
            project_id="proj_1",
            actor_id="owner_1",
            actor_role="owner",
            mode="live",
            config=config,
            credential_resolver=cred_resolver,
        )
        assert decision["live_provider_authorization"]["allowed"] is False
        assert decision["live_provider_authorization"]["reason"] == expected
        return decision

    check(_live_config(operator_live_enabled=False), expected="LIVE_MODEL_NOT_ENABLED")
    check(_live_config(live_provider=None), expected="LIVE_MODEL_NOT_CONFIGURED")
    check(_live_config(live_model=None), expected="LIVE_MODEL_NOT_CONFIGURED")
    check(_live_config(live_provider="local"), expected="LIVE_MODEL_PROVIDER_UNSUPPORTED")
    check(_live_config(live_provider="unknown-provider"), expected="LIVE_MODEL_PROVIDER_UNSUPPORTED")
    check(
        _live_config(live_max_cost_usd=0.0, live_verified_zero_cost=False),
        expected="LIVE_MODEL_COST_GUARD_REQUIRED",
    )
    check(_live_config(), expected="LIVE_MODEL_WORKSPACE_BYOK_NOT_CONFIGURED")

    db.add(WorkspaceModel(workspace_id="ws_1", provider="openai", model="gpt-4o-mini"))
    db.commit()
    check(_live_config(), expected="LIVE_MODEL_WORKSPACE_KEY_NOT_CONFIGURED")

    db.add(WorkspaceProviderKey(workspace_id="ws_1", provider="openai", ciphertext="sealed"))
    db.commit()
    check(_live_config(), expected="LIVE_MODEL_CREDENTIAL_RESOLUTION_UNAVAILABLE")

    check(
        _live_config(),
        cred_resolver=lambda _db, _ws, _prov: None,
        expected="LIVE_MODEL_CREDENTIAL_UNAVAILABLE",
    )
    authorized = evaluate_proposer_authorization(
        db,
        workspace_id="ws_1",
        project_id="proj_1",
        actor_id="owner_1",
        actor_role="owner",
        mode="live",
        config=_live_config(),
        credential_resolver=lambda _db, _ws, _prov: "resolved-secret-key",
    )
    live = authorized["live_provider_authorization"]
    assert live["allowed"] is True
    assert live["reason"] == "LIVE_MODEL_AUTHORIZED"
    assert live["credential_resolution"] == "sanctioned_server_side"
    assert live["live_calls"] is False
    assert authorized["_resolved_key"] == "resolved-secret-key"
    assert "resolved-secret-key" not in json.dumps(live)


def test_cross_workspace_byok_configuration_does_not_authorize(db):
    db.add_all(
        [
            WorkspaceModel(workspace_id="ws_2", provider="openai", model="gpt-4o-mini"),
            WorkspaceProviderKey(workspace_id="ws_2", provider="openai", ciphertext="sealed"),
        ]
    )
    db.commit()
    decision = evaluate_proposer_authorization(
        db,
        workspace_id="ws_1",
        project_id="proj_1",
        actor_id="owner_1",
        actor_role="owner",
        mode="live",
        config=_live_config(),
        credential_resolver=lambda _db, _ws, _prov: "k",
    )
    assert decision["live_provider_authorization"]["reason"] == "LIVE_MODEL_WORKSPACE_BYOK_NOT_CONFIGURED"


def test_omniroute_zero_cost_no_key_route_can_be_authorized(db):
    db.add(WorkspaceModel(workspace_id="ws_1", provider="omniroute", model="auto"))
    db.commit()
    config = _live_config(
        live_provider="omniroute",
        live_model="auto",
        live_max_cost_usd=0.0,
        live_verified_zero_cost=True,
    )
    decision = evaluate_proposer_authorization(
        db,
        workspace_id="ws_1",
        project_id="proj_1",
        actor_id="owner_1",
        actor_role="owner",
        mode="live",
        config=config,
        credential_resolver=lambda _db, _ws, _prov: None,
    )
    assert decision["live_provider_authorization"]["allowed"] is True


def test_factory_denials_and_offline_labelling(db):
    denied = make_workflow_proposer_factory(_offline_config())
    with pytest.raises(ProposerAuthorizationError) as exc:
        denied(db=db, workspace_id="ws_1", project_id="proj_1", actor_id="stranger", actor_role="owner")
    assert exc.value.code == "MODEL_NOT_AUTHORIZED"
    assert "proposal_permission" in exc.value.decision
    assert "live_provider_authorization" in exc.value.decision

    disabled = make_workflow_proposer_factory(WorkflowProposerConfig(mode="disabled"))
    with pytest.raises(RuntimeError):
        disabled(db=db, workspace_id="ws_1", project_id="proj_1", actor_id="owner_1", actor_role="owner")

    det = make_workflow_proposer_factory(_offline_config())(db=db, workspace_id="ws_1", project_id="proj_1", actor_id="owner_1", actor_role="owner")
    assert isinstance(det, OfflineDeterministicProposer)
    desc = det.describe()
    assert desc["provider"] == "mercurivops-offline"
    assert desc["model"] == OFFLINE_DETERMINISTIC_MODEL
    assert desc["offline"] is True
    assert desc["live_calls"] is False
    assert desc["authorization_mode"] == "offline_proposal_permission_only"
    assert desc["offline_quality_label"]
    assert desc["live_provider_authorization"]["allowed"] is False

    scripted = make_workflow_proposer_factory(_offline_config("offline_scripted_fixture"))(
        db=db, workspace_id="ws_1", project_id="proj_1", actor_id="owner_1", actor_role="owner"
    )
    assert isinstance(scripted, OfflineScriptedFixtureProposer)
    assert scripted.describe()["model"] == OFFLINE_SCRIPTED_MODEL
    assert scripted.describe()["offline"] is True

    live_denied = make_workflow_proposer_factory(_live_config())
    with pytest.raises(ProposerAuthorizationError) as live_exc:
        live_denied(db=db, workspace_id="ws_1", project_id="proj_1", actor_id="owner_1", actor_role="owner")
    assert live_exc.value.code == "LIVE_MODEL_WORKSPACE_BYOK_NOT_CONFIGURED"


def test_factory_live_authorized_returns_gateway_model_without_live_call(db):
    db.add_all(
        [
            WorkspaceModel(workspace_id="ws_1", provider="openai", model="gpt-4o-mini"),
            WorkspaceProviderKey(workspace_id="ws_1", provider="openai", ciphertext="sealed"),
        ]
    )
    db.commit()
    factory = make_workflow_proposer_factory(
        _live_config(), credential_resolver=lambda _db, _ws, _prov: "resolved-secret-key"
    )
    model = factory(
        db=db, workspace_id="ws_1", project_id="proj_1", actor_id="owner_1", actor_role="owner"
    )
    from foundation.v3.engineering_workflow import GatewayEngineeringModel

    assert isinstance(model, GatewayEngineeringModel)
    assert model.authorization_decision["live_provider_authorization"]["allowed"] is True
    description = json.dumps(model.describe(), default=str)
    assert "resolved-secret-key" not in description
    # Model was constructed only; no provider call was made (live_calls False).
    assert model.authorization_decision["live_provider_authorization"]["live_calls"] is False


def test_offline_proposer_diagnoses_only_available_evidence_and_labels_limits():
    proposer = OfflineDeterministicProposer(
        evaluate_proposer_authorization(
            None,
            workspace_id="ws_1",
            project_id="proj_1",
            actor_id="owner_1",
            actor_role="owner",
            mode="offline_deterministic",
            config=_offline_config(),
        )
        if False
        else {
            "proposal_permission": {"allowed": True},
            "live_provider_authorization": {"allowed": False, "reason": "LIVE_MODEL_NOT_REQUESTED"},
        }
    )
    with pytest.raises(ValueError):
        proposer.diagnose(evidence_items=[])
    diag = proposer.diagnose(
        objective="Investigate calculator failure",
        evidence_items=[
            {
                "evidence_id": "ev_file_1",
                "evidence_type": "repository_file",
                "path": "calculator.py",
                "availability": "available",
                "details": {"content": "def multiply(a, b):\n    return a + b\n"},
            },
            {
                "evidence_id": "ev_log_missing",
                "evidence_type": "ci_log",
                "availability": "unavailable",
                "failure_code": "CAPABILITY_GAP_CI_JOB_LOGS",
            },
        ],
    )
    assert diag["actionable"] is False
    assert diag["edits"] == []
    assert "ev_file_1" in diag["supporting_evidence_ids"]
    assert "ev_log_missing" not in diag["supporting_evidence_ids"]
    assert any("Offline deterministic" in item for item in diag["limitations"])
    assert any("ev_log_missing" in item for item in diag["missing_evidence"])
    with pytest.raises(ValueError, match="OFFLINE_PROPOSAL_UNSUPPORTED"):
        proposer.propose(evidence_files=[])


def test_offline_scripted_fixture_is_deterministic_and_labelled():
    proposer = OfflineScriptedFixtureProposer(
        {
            "proposal_permission": {"allowed": True},
            "live_provider_authorization": {"allowed": False, "reason": "LIVE_MODEL_NOT_REQUESTED"},
        }
    )
    evidence_items = [
        {
            "evidence_id": "ev_file_calc",
            "evidence_type": "repository_file",
            "path": "calculator.py",
            "availability": "available",
            "details": {"content": "def multiply(a, b):\n    return a + b\n"},
        }
    ]
    diag = proposer.diagnose(objective="Fix multiply", evidence_items=evidence_items)
    assert diag["actionable"] is True
    assert diag["confidence"] == 1.0
    assert diag["edits"][0]["path"] == "calculator.py"
    assert "return a * b" in diag["edits"][0]["content"]
    assert "scripted fixture" in " ".join(diag["limitations"]).lower()
    proposal = proposer.propose(
        evidence_files=[
            {"path": "calculator.py", "content": "def multiply(a, b):\n    return a + b\n"}
        ]
    )
    assert proposal.edits[0].path == "calculator.py"
    assert "return a * b" in proposal.edits[0].content
