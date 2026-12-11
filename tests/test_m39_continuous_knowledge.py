from __future__ import annotations

import json
import socket
import time
from pathlib import Path

import httpcore
import httpx
import pytest
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.agent_runtime.reliability import (
    ProviderCooldownError,
    ProviderReliabilityController,
    classify_provider_error,
)
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.store import Base, TechKnowledgeSource, TechRefreshJob, database
from foundation.v3 import (
    KnowledgeIngestionWorker,
    ResearchEvidenceRecord,
    ResearchService,
    TechnologyKnowledgeStore,
    build_seed_knowledge_store,
    chunk_document_sections,
    extract_safe_document,
    resolve_canonical_technology,
    search_technology_knowledge,
)
from foundation.v3.safe_fetch import _PinnedDNSNetworkBackend


@pytest.mark.security
def test_m39_pinned_dns_backend_prevents_toctou(monkeypatch) -> None:
    captured: list[str] = []

    def fake_connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        captured.append(host)
        return "mock_stream"

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect_tcp)
    backend = _PinnedDNSNetworkBackend({"docs.example.com": "93.184.216.34"})
    res = backend.connect_tcp("docs.example.com", 443)
    assert res == "mock_stream"
    assert captured == ["93.184.216.34"]


@pytest.mark.unit
def test_m39_provider_reliability_error_classes_and_cooldown() -> None:
    ctrl = ProviderReliabilityController(max_accumulated_retry_seconds=5.0)

    class QuotaErr(Exception):
        pass

    class AuthErr(Exception):
        pass

    assert classify_provider_error(QuotaErr("insufficient_quota: tokens per day exceeded")) == "QUOTA_EXHAUSTED"
    assert classify_provider_error(AuthErr("401 invalid api key")) == "AUTH_FAILURE"

    calls = {"n": 0}

    def fail_quota():
        calls["n"] += 1
        raise QuotaErr("tokens per day limit reached")

    with pytest.raises(QuotaErr):
        ctrl.execute_with_guard("groq", fail_quota, sleep_fn=lambda _: None)
    assert calls["n"] == 1  # Quota exhaustion must NOT retry

    with pytest.raises(ProviderCooldownError):
        ctrl.execute_with_guard("groq", lambda: "ok", sleep_fn=lambda _: None)


@pytest.mark.integration
def test_m39_persistent_knowledge_survives_restart_and_isolates_workspaces(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'm39_persist.sqlite3'}"
    engine, factory = database(db_url)
    Base.metadata.create_all(engine)

    store1 = build_seed_knowledge_store(session_factory=factory)
    now = time.time()
    doc = extract_safe_document(
        "<html><title>Kubernetes 1.32</title><h1>Pods</h1><p>Kubernetes orchestrates containers.</p><pre><code>kubectl get pods</code></pre></html>",
        content_type="text/html",
        source_url="https://kubernetes.io/docs/",
    )
    chunks = chunk_document_sections(doc)
    assert len(chunks) >= 1

    store1.add_evidence(
        ResearchEvidenceRecord(
            evidence_id="ev_k8s_pub",
            technology="kubernetes",
            source_url="https://kubernetes.io/docs/",
            source_type="official_documentation",
            trust_classification="official",
            source_version="1.32",
            document_title=doc.title,
            retrieved_at=now,
            last_verified_at=now,
            content_hash="hash_pub_1",
            excerpt=doc.main_text[:400],
            chunks=chunks,
        )
    )
    store1.add_evidence(
        ResearchEvidenceRecord(
            evidence_id="ev_priv_ws_a",
            technology="kubernetes",
            workspace_id="ws_a",
            source_url="https://internal.example.com/k8s",
            source_type="private_doc",
            trust_classification="official",
            retrieved_at=now,
            last_verified_at=now,
            content_hash="hash_priv_a",
            excerpt="Internal cluster policy for ws_a only",
        )
    )
    store1.add_edge(
        source_tech="kubernetes",
        relation="INTEGRATES_WITH",
        target_tech="helm",
        evidence_id="ev_k8s_pub",
        provenance="officially_documented",
    )
    store1.add_edge(
        source_tech="kubernetes",
        relation="USES",
        target_tech="private-fixture-target",
        evidence_id="ev_priv_ws_a",
    )

    # Simulate fresh process restart with new TechnologyKnowledgeStore bound to same SQLite DB
    store2 = TechnologyKnowledgeStore(session_factory=factory)
    assert "kubernetes" in store2.list_technologies()
    assert store2.get_evidence("ev_k8s_pub") is not None
    assert store2.get_evidence("ev_priv_ws_a", workspace_id="ws_b") is None
    assert store2.get_evidence("ev_priv_ws_a", workspace_id="ws_a") is not None
    edges = store2.query_edges(technology="kubernetes", relation="INTEGRATES_WITH")
    assert len(edges) == 1 and edges[0]["target_tech"] == "helm"
    assert store2.query_edges(relation="USES", workspace_id="ws_b") == []
    assert store2.query_edges(relation="USES", workspace_id="ws_a")[0]["target_tech"] == "private-fixture-target"

    hits_b = search_technology_knowledge(store2, "k8s", workspace_id="ws_b")
    assert any(h["evidence_id"] == "ev_k8s_pub" for h in hits_b)
    assert all(h["evidence_id"] != "ev_priv_ws_a" for h in hits_b)
    engine.dispose()


@pytest.mark.integration
def test_m39_scheduler_worker_lease_recovery_and_conditional_revisions(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    db_url = f"sqlite:///{tmp_path / 'm39_worker.sqlite3'}"
    engine, factory = database(db_url)
    Base.metadata.create_all(engine)

    store = TechnologyKnowledgeStore(session_factory=factory)
    with factory() as db:
        from foundation.store import TechKnowledgeEntry

        db.add(TechKnowledgeEntry(id="opentofu", canonical_name="opentofu", category="iac", updated_at=100))
        db.add(
            TechKnowledgeSource(
                id="src_tofu",
                technology_id="opentofu",
                canonical_url="https://opentofu.org/docs/",
                source_category="official_documentation",
                authority="official",
                allowed_scope="https://opentofu.org/docs/",
                refresh_interval_seconds=60,
                policy_state="enabled",
            )
        )
        db.commit()

    mode = {"step": "v1"}

    def handler(request: httpx.Request) -> httpx.Response:
        if mode["step"] == "v1":
            return httpx.Response(200, headers={"content-type": "text/html", "etag": '"t1"'}, content=b"<html><title>OpenTofu v1.9</title><p>Initial OpenTofu docs.</p></html>")
        if mode["step"] == "304":
            return httpx.Response(304, headers={"etag": '"t1"'})
        if mode["step"] == "v2":
            return httpx.Response(200, headers={"content-type": "text/html", "etag": '"t2"'}, content=b"<html><title>OpenTofu v1.10</title><p>Updated OpenTofu v1.10 docs.</p></html>")
        return httpx.Response(429, headers={"retry-after": "5"})

    svc = ResearchService(store=store, transport=httpx.MockTransport(handler))
    worker = KnowledgeIngestionWorker(factory, svc)

    # 1. Enqueue deduplicated
    j1 = worker.scheduler.enqueue_due_jobs(now_ts=1000)
    j2 = worker.scheduler.enqueue_due_jobs(now_ts=1000)
    assert len(j1) == 1 and len(j2) == 0

    # 2. Emergency halt blocks worker
    halted = worker.run_once("w1", kill_switch_fn=lambda: "emergency_halt", now_ts=1000)
    assert halted["status"] == "BLOCKED"

    # 3. Initial fetch (zero LLM calls)
    r1 = worker.run_once("w1", now_ts=1000)
    assert r1["status"] == "SUCCEEDED"
    assert r1["outcome"] == "NEW_REVISION_PERSISTED"
    assert r1["llm_calls"] == 0
    ev1 = r1["evidence_id"]

    # 4. Conditional 304 -> no duplicate revision
    mode["step"] = "304"
    worker.scheduler.enqueue_due_jobs(now_ts=1200)
    r2 = worker.run_once("w1", now_ts=1200)
    assert r2["outcome"] == "304_UNCHANGED"
    assert len(store.find_evidence("opentofu")) == 1

    # 5. Changed content -> new revision + historical preserved
    mode["step"] = "v2"
    worker.scheduler.enqueue_due_jobs(now_ts=1400)
    r3 = worker.run_once("w1", now_ts=1400)
    assert r3["outcome"] == "NEW_REVISION_PERSISTED"
    assert r3["evidence_id"] != ev1
    assert len(store.find_evidence("opentofu")) == 2

    # 6. Lease recovery after simulated worker crash
    with factory() as db:
        db.add(
            TechRefreshJob(
                id="job_abandoned",
                source_id="src_tofu",
                technology_id="opentofu",
                status="LEASED",
                priority=1,
                attempts=1,
                max_attempts=3,
                next_run_at=1000,
                lease_owner="dead_worker",
                lease_expires_at=1500,
                created_at=1000,
                updated_at=1000,
            )
        )
        db.commit()
    recovered = worker.scheduler.claim_next_job("w2", now_ts=1600)
    assert recovered is not None and recovered.id == "job_abandoned"
    engine.dispose()


@pytest.mark.integration
def test_m39_taxonomy_deep_agent_tools_and_api(tmp_path: Path) -> None:
    canon = resolve_canonical_technology("k8s")
    assert canon["canonical_id"] == "kubernetes"
    assert resolve_canonical_technology("tofu")["canonical_id"] == "opentofu"

    svc = ResearchService()
    svc.store.add_evidence(
        ResearchEvidenceRecord(
            evidence_id="ev_k8s_tool",
            technology="kubernetes",
            source_url="https://kubernetes.io/docs/",
            source_type="official_documentation",
            retrieved_at=time.time(),
            last_verified_at=time.time(),
            content_hash="abc",
            excerpt="Kubernetes deployments manage stateless pods.",
        )
    )
    ctx = ToolRuntimeContext(workspace_id="ws_m39", research_service=svc)
    tools = build_governed_tools(ctx)
    hits = json.loads(tools["search_persisted_knowledge"].invoke({"query": "k8s"}))
    assert hits["matches"][0]["technology"] == "kubernetes"

    tax = json.loads(tools["inspect_technology_taxonomy_and_graph"].invoke({"technology": "k8s"}))
    assert tax["taxonomy"]["canonical_id"] == "kubernetes"
    assert tax["evidence_count"] >= 1

    api = app_module.create_app(f"sqlite:///{tmp_path / 'm39_api.sqlite3'}")
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        reg = client.post(
            "/auth/register",
            json={"email": "m39@example.com", "password": "StrongPassword123!", "name": "M39 Tester"},
        )
        assert reg.status_code in (200, 201)
        ws_id = client.post("/workspaces", json={"name": "M39 Lab"}).json()["id"]
        cat = client.get(f"/workspaces/{ws_id}/knowledge/catalogue")
        assert cat.status_code == 200
        assert "kubernetes" in cat.json()["technologies"]
