"use client";

import { GitHubAppRepositories } from "./github-app-repositories";
import { AppServer } from "./app-server";
import { ModelTracking } from "./model-tracking";
import { Monitoring } from "./monitoring";
import { SlackAlerts } from "./slack-alerts";
import { ToolRow } from "./tool-row";
import { AppLogo, hasLogo } from "./app-logo";
import { Modal } from "./modal";
import { FormEvent, useCallback, useEffect, useState } from "react";
import CiReview from "../../app/ci-review";
import ConnectorConnections from "../../app/connector-connections";
import ModelSettings from "../../app/model-settings";
import { CloudPanel, OperationsPanel } from "../../app/phase3-cloud";
import ReadinessPanel from "../../app/phase4-readiness";
import EcosystemPanel from "../../app/phase5-ecosystem";
import { failureMessage, load, loadDirectProviders, loadOrPost, post, Project, put, request, Repository, Workspace } from "../../lib/workspace-api";
import type { DirectProviderMetadata } from "../../lib/workspace-api";
import { SelfServiceConnections } from "./self-service-connections";
import { MageExecutions } from "./mage-executions";
import { providerLabel } from "./chat-tools";
import { WorkspaceIcon } from "./workspace-icon";
import { AccountAuthorization } from "./account-authorization";
import { GitHubAccountResources } from "./github-account-resources";
import { PlanContent } from "./plan-content";
import type { PlanSummary } from "./conversation-types";

type ViewProps = { base: string; repositories: Repository[]; owner: boolean };
type DraftedPlanItem = PlanSummary & { plan_type?: string; requested_risk_level?: string };
type WorkspaceRun = {
  id: string; conversation_id: string | null; thread_id: string | null;
  status: string; summary: string; created_at: number; cancel_requested: boolean;
  drafted_plans?: DraftedPlanItem[];
};

export function ExecutionsView({ base, repositories, owner, repoId, choose, objective, projects, projectId, setProjectId, currentPlans, currentConversation }: ViewProps & {
  repoId: string; choose: (id: string) => void; objective?: string;
  projects: Project[]; projectId: string; setProjectId: (id: string) => void;
  currentPlans: PlanSummary[]; currentConversation: string | null;
}) {
  const [recentRuns, setRecentRuns] = useState<WorkspaceRun[]>([]);
  const [runsLoaded, setRunsLoaded] = useState(false);
  const [runsError, setRunsError] = useState("");
  const [runsRevision, setRunsRevision] = useState(0);
  useEffect(() => {
    let current = true;
    setRunsLoaded(false);
    setRunsError("");
    load<WorkspaceRun[]>(base + "/runs?limit=20")
      .then(items => { if (current) {
        if (!Array.isArray(items)) throw new Error("The execution history response was invalid.");
        setRecentRuns(items); setRunsLoaded(true);
      } })
      .catch(error => { if (current) { setRunsError(failureMessage(error)); setRunsLoaded(true); } });
    return () => { current = false; };
  }, [base, runsRevision]);

  const repo = repositories.find(item => item.id === repoId);
  const recordedPlans = recentRuns.flatMap(run =>
    (Array.isArray(run.drafted_plans) ? run.drafted_plans : []).map(plan => ({
      ...plan,
      runId: run.id,
      conversationId: run.conversation_id,
      createdAt: run.created_at,
    })),
  );
  const draftedPlans = [...recordedPlans, ...currentPlans
    .filter(plan => !recordedPlans.some(record =>
      (plan.plan_id && plan.plan_id === record.plan_id) || (plan.digest && plan.digest === record.digest)))
    .map(plan => ({ ...plan, runId: "", conversationId: currentConversation, createdAt: 0 }))];
  return <div className="workspace-sections">
    <div className="status-band" aria-label="Execution status summary">
      <span className={["pill", repo ? (repo.needs_index ? "warn" : "success") : ""].filter(Boolean).join(" ")}>
        {repo ? (repo.needs_index ? "Repository refresh required" : "Repository indexed") : "No repository selected"}
      </span>
      <span className={["pill", projectId ? "success" : ""].filter(Boolean).join(" ")}>
        {projectId ? "Mage project selected" : "Awaiting project selection"}
      </span>
      {draftedPlans.length > 0 && <span className="pill">{draftedPlans.length} recorded plan{draftedPlans.length === 1 ? "" : "s"}</span>}
    </div>
    {draftedPlans.length > 0 && <section className="card stack" aria-label="Drafted execution plans" data-testid="executions-drafted-plans">
      <h2>Drafted execution plans</h2>
      <ul className="stack">{draftedPlans.map((plan, idx) => <li key={plan.plan_id || plan.digest || idx} className="card stack">
        <PlanContent plan={plan} />
        <div className="row">
          {plan.requested_risk_level && <span className="pill warn">{plan.requested_risk_level}</span>}
          {plan.plan_type && <small className="muted">{plan.plan_type}</small>}
        </div>
        {plan.runId && <small className="muted">Run <code>{plan.runId.slice(0, 12)}</code></small>}
        <div className="row">
          {plan.digest && <button type="button" className="ghost" onClick={() => { void navigator.clipboard?.writeText(plan.digest!); }}>Copy digest</button>}
          {plan.conversationId && <a className="ghost" href={`/?conversation=${encodeURIComponent(plan.conversationId)}`}>Open conversation</a>}
        </div>
      </li>)}</ul>
    </section>}
    <section className="card stack" aria-label="Recent Chat executions">
      <h2>Recent Chat & agent executions</h2>
      {!runsLoaded ? <p role="status" className="muted">Loading recent executions…</p>
        : runsError ? <div className="row" role="alert"><span>Execution history could not be refreshed. {runsError}</span>
          <button type="button" className="ghost" onClick={() => setRunsRevision(value => value + 1)}>Retry</button></div>
        : recentRuns.length === 0 ? <p className="muted">No Chat or agent runs recorded yet.</p>
        : <ul className="stack">{recentRuns.map(run => <li key={run.id} className="data-row">
          <div className="stack">
            <div className="row">
              <span className={`pill ${run.status === "COMPLETED" ? "success" : run.status === "FAILED" ? "warn" : ""}`}>{run.status}</span>
              <small className="muted">{new Date(run.created_at * 1000).toLocaleString()}</small>
              <code>{run.id.slice(0, 12)}</code>
            </div>
            {run.summary && <small>{run.summary}</small>}
          </div>
          {run.conversation_id && <a className="ghost" href={`/?conversation=${encodeURIComponent(run.conversation_id)}`}>Open conversation</a>}
        </li>)}</ul>}
    </section>
    <label className="standalone-field">Repository for plans
      <select value={repoId} onChange={event => choose(event.target.value)}>
        <option value="">Select a repository</option>
        {repositories.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>
    {repo ? <CiReview key={repo.id} base={base} repository={repo.id} commit={repo.commit}
      indexEpoch={repo.index_epoch} objectiveHint={objective} stale={repo.needs_index} owner={owner}
      request={loadOrPost} /> : <p className="muted">Select an indexed repository to review and run plans.</p>}
    {projects.length > 0 && <label className="standalone-field">Project for Mage operations
      <select value={projectId} onChange={event => setProjectId(event.target.value)}>
        <option value="">Select a project</option>
        {projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>}
    {projectId && <MageExecutions key={projectId} base={base} projectId={projectId} />}
  </div>;
}

type Connection = {
  id: string; connector_id: string; target_id: string; label: string;
  connector_version?: string;
  target_kind?: string; maturity?: string | null; permissions?: string[];
  credential_required?: boolean; approval_required_capabilities?: string[];
  status: "active" | "revoked" | "reconnect_required";
  availability: "available" | "blocked" | "verification_required";
  capabilities: string[]; last_verified_at: number | null;
};
type Inventory = { name: string; agent_version: string; capabilities: string[] };
type Snapshot = { operation_id: string; snapshot_at: number; paths: string[] };
type ResearchProvider = { provider_id: string; category: string; configured_available: boolean };
type ConnectionHealth = { state: string; checked_at: number; fresh_until: number };
type CatalogConnector = { connector_id: string; name: string; version: string; description?: string;
  authentication_methods?: string[];
  reviewed_mcp?: { server_identity: string; server_version: string; transport: string; protocol_revision: string;
    tool_name: string; input_schema: object; output_schema: object };
  provisioning?: { target_kind: string; credential_reference_required: boolean } };

type DirectAccount = {
  connection_id: string; provider_id: string; display_name: string;
  owner_id?: string; auth_strategy?: string;
  ownership_scope?: string; project_id?: string | null;
  status: string; health_status?: string; revision?: number; verified_at?: string | null;
  authorized_resources?: string[]; credential_ref?: string | null;
};

const APP_DESCRIPTIONS: Record<string, string> = {
  aws: "Inspect and operate authorized AWS resources.", azure_cloud: "Work with authorized Azure resources.",
  gcp: "Work with authorized Google Cloud resources.", kubernetes: "Inspect and operate cluster workloads.",
  mage: "Inspect and run approved data and ML pipelines.",
};
const GUIDED_APPS = [
  { id: "aws", name: "AWS", category: "Cloud" }, { id: "azure_cloud", name: "Microsoft Azure", category: "Cloud" },
  { id: "gcp", name: "Google Cloud", category: "Cloud" }, { id: "kubernetes", name: "Kubernetes", category: "Infrastructure" },
  { id: "mage", name: "Mage", category: "Data" },
];
const SIGN_IN_PROVIDERS = new Set(["github", "gitlab"]);
const DIRECTORY_ORDER = new Map([
  "github", "gitlab", "google_drive", "azure_cloud", "aws", "gcp", "slack", "jenkins", "kubernetes", "mage", "grafana", "notion",
].map((id, index) => [id, index]));

function AppMark({ id, name, category }: { id: string; name: string; category: string }) {
  if (hasLogo(id)) return <span className="app-mark logo" aria-hidden="true"><AppLogo id={id} /></span>;
  return <span className="app-mark" data-category={category} aria-hidden="true">{name.trim().split(/\s+/).map(word => word[0]).join("").slice(0, 2).toUpperCase()}</span>;
}
type Setup =
  | { kind: "account"; provider: DirectProviderMetadata }
  | { kind: "project"; connector: CatalogConnector };

export function ConnectionsView({ base, repositories, projects, owner, userId, guide, tab, changeTab, refresh, openChat }: ViewProps & {
  refresh: () => Promise<void>; openChat: (project: string) => void;
  projects: Project[]; userId?: string; guide: (id: string) => void;
  tab: "discover" | "connected"; changeTab: (tab: "discover" | "connected") => void;
}) {
  const [broker, setBroker] = useState<{ provider: string; base_url?: string | null; credential_configured: boolean; self_hosted: boolean; status: string; reason: string } | null>(null);
  const [ocStatus, setOcStatus] = useState<{ reachable: boolean; github_ready: boolean; github_connected: boolean; github_auth_configs: { id: string; name?: string; auth_method_id?: string; status?: string }[]; github_connections: { id: string; status: string; label?: string }[]; reason: string } | null>(null);
  const [ocBusy, setOcBusy] = useState(false);
  const [brokerChecked, setBrokerChecked] = useState(false);
  const [ocNotice, setOcNotice] = useState("");
  const [ocError, setOcError] = useState("");
  const refreshOpenConnector = useCallback(async () => {
    setOcBusy(true); setOcError("");
    try {
      const data = await load<{ reachable: boolean; github_ready: boolean; github_connected: boolean; github_auth_configs: { id: string; name?: string; auth_method_id?: string; status?: string }[]; github_connections: { id: string; status: string; label?: string }[]; reason: string }>(base + "/integrations/openconnector/status");
      setOcStatus(data);
    } catch (err) {
      setOcError(failureMessage(err));
    } finally {
      setOcBusy(false);
    }
  }, [base]);
  const connectGitHubViaOpenConnector = useCallback(async () => {
    setOcBusy(true); setOcError(""); setOcNotice("");
    try {
      const res = await post<{ ok: boolean; url?: string; message?: string; fix?: string }>(base + "/integrations/openconnector/github/connect-link", {});
      if (res.url && /^https?:\/\//i.test(res.url)) {
        window.open(res.url, "_blank", "noopener,noreferrer");
        setOcNotice("Opened Open Connector GitHub sign-in in a new tab. Return here and click Refresh status once finished.");
      } else {
        setOcNotice(res.message || "Connect link created.");
      }
    } catch (err) {
      setOcError(failureMessage(err));
    } finally {
      setOcBusy(false);
    }
  }, [base]);
  useEffect(() => {
    let active = true;
    load<{ provider: string; base_url?: string | null; credential_configured: boolean; self_hosted: boolean; status: string; reason: string }>(base + "/integrations/broker")
      .then(info => {
        if (!active) return;
        setBroker(info);
        if (info.provider === "openconnector" && info.status === "configured") {
          void load<{ reachable: boolean; github_ready: boolean; github_connected: boolean; github_auth_configs: { id: string; name?: string; auth_method_id?: string; status?: string }[]; github_connections: { id: string; status: string; label?: string }[]; reason: string }>(base + "/integrations/openconnector/status")
            .then(status => { if (active) setOcStatus(status); })
            .catch(() => {})
            .finally(() => { if (active) setBrokerChecked(true); });
        } else setBrokerChecked(true);
      })
      .catch(() => { if (active) { setBroker(null); setBrokerChecked(true); } });
    return () => { active = false; };
  }, [base]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [accounts, setAccounts] = useState<DirectAccount[]>([]);
  const [accountsReady, setAccountsReady] = useState(false);
  const [catalog, setCatalog] = useState<CatalogConnector[]>([]);
  const [providers, setProviders] = useState<ResearchProvider[]>([]);
  const [directProviders, setDirectProviders] = useState<DirectProviderMetadata[]>([]);
  const [directProvidersLoading, setDirectProvidersLoading] = useState(true);
  const [directProviderError, setDirectProviderError] = useState("");
  const [deviceError, setDeviceError] = useState("");
  const [connectionError, setConnectionError] = useState("");
  const [providerError, setProviderError] = useState("");
  const [inventory, setInventory] = useState<Inventory>();
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [checking, setChecking] = useState(false);
  const [changing, setChanging] = useState(false);
  const [health, setHealth] = useState<Record<string, ConnectionHealth>>({});
  const [checkingHealth, setCheckingHealth] = useState(false);
  const [search, setSearch] = useState("");
  const [setup, setSetup] = useState<Setup>();
  const [focusedBusy, setFocusedBusy] = useState(false);
  const [focusedError, setFocusedError] = useState("");
  const [managed, setManaged] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [popup, setPopup] = useState<"" | "mcp" | "local_agent">("");
  const [selectedConnector, setSelectedConnector] = useState("");
  const [authorization, setAuthorization] = useState<DirectProviderMetadata>();
  const [additionalAccount, setAdditionalAccount] = useState(false);
  const [authOptions, setAuthOptions] = useState<Record<string, boolean>>();
  const [composioGithubReady, setComposioGithubReady] = useState(false);
  const [gitlabProjects, setGitlabProjects] = useState<{ id: number; name: string }[]>();

  const refreshAccounts = useCallback(async () => {
    const [instances, direct] = await Promise.all([
      load<Connection[]>(base + "/connectors/instances?include_all=true"),
      load<{ connections: DirectAccount[] }>(base + "/connections/v31"),
    ]);
    setConnections(instances);
    setAccounts(direct.connections ?? []);
    setAccountsReady(true);
  }, [base]);
  const authorized = useCallback(async () => {
    setAuthorization(undefined);
    changeTab("connected");
    try { await refreshAccounts(); } catch (error) { setConnectionError(failureMessage(error)); }
  }, [changeTab, refreshAccounts]);

  const refreshDirectProviders = useCallback(async () => {
    setDirectProvidersLoading(true);
    setDirectProviderError("");
    try {
      const items = await loadDirectProviders(base);
      setDirectProviders(items);
    } catch (error) {
      setDirectProviderError(failureMessage(error));
    } finally {
      setDirectProvidersLoading(false);
    }
  }, [base]);

  useEffect(() => {
    let current = true;
    load<CatalogConnector[]>(base + "/connectors/catalog").then(items => { if (current) setCatalog(items); })
      .catch(error => { if (current) setConnectionError(failureMessage(error)); });
    load<Record<string, boolean>>(base + "/account-authorization").then(items => { if (current) setAuthOptions(items); })
      .catch(() => { if (current) setAuthOptions({}); });
    load<{ toolkits?: { toolkit: string }[] }>(base + "/managed-integrations/catalog")
      .then(data => { if (current) setComposioGithubReady(Boolean(data.toolkits?.some(t => t.toolkit === "github"))); })
      .catch(() => { if (current) setComposioGithubReady(false); });
    load<{ providers: ResearchProvider[] }>(base + "/research/providers")
      .then(result => { if (current) setProviders(result.providers); })
      .catch(error => { if (current) setProviderError(failureMessage(error)); });
    void refreshDirectProviders();
    refreshAccounts().catch(error => { if (current) setConnectionError(failureMessage(error)); });
    return () => { current = false; };
  }, [base, refreshAccounts, refreshDirectProviders]);

  useEffect(() => {
    const refresh = () => { void refreshAccounts().catch(() => undefined); };
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refreshAccounts]);

  const projectDefinitions = catalog.filter(item => item.provisioning?.target_kind === "project");
  const projectConnectors = connections.filter(item => item.target_kind === "project");
  const devices = connections.filter(item => item.connector_id === "local-agent");
  const knowledge = connections.find(item => item.connector_id === "knowledge");
  const selectedMcp = setup?.kind === "project" ? setup.connector.reviewed_mcp : undefined;
  const selectedDefinition = projectDefinitions.find(item => item.connector_id === selectedConnector);
  const formMcp = selectedDefinition?.reviewed_mcp;

  function categoryOf(connectorId: string): string {
    if (/github|gitlab|jenkins|devops/.test(connectorId)) return "Development";
    if (/aws|azure|gcp|google|registry/.test(connectorId)) return "Cloud";
    if (/kubernetes|kube|helm|gitops|docker|ssh|local_agent/.test(connectorId)) return "Infrastructure";
    if (/mage|data|postgres/.test(connectorId)) return "Data";
    if (/mcp/.test(connectorId)) return "Custom MCP";
    return "Other";
  }

  type Entry = { key: string; name: string; category: string; description: string;
    connectorId: string; setup?: Setup; action?: "guided" | "planned" };
  const entries: Entry[] = [
    ...directProviders.map(provider => ({
      key: "account:" + provider.provider_id, name: provider.display_name, category: provider.category,
      description: provider.description || provider.auth_hint, connectorId: provider.provider_id,
      setup: { kind: "account", provider } as Setup,
    })),
    ...GUIDED_APPS.map(item => ({ key: item.id, name: item.name, category: item.category,
      description: APP_DESCRIPTIONS[item.id], connectorId: item.id, action: "guided" as const })),
    ...projectDefinitions.map(connector => ({
      key: "project:" + connector.connector_id, name: connector.name,
      category: categoryOf(connector.connector_id),
      description: connector.description || "Connect this service to a project.",
      connectorId: connector.connector_id, setup: { kind: "project", connector } as Setup,
    })),
  ].filter((entry, index, all) => all.findIndex(item => item.connectorId === entry.connectorId) === index)
    .sort((left, right) => (DIRECTORY_ORDER.get(left.connectorId) ?? 99) - (DIRECTORY_ORDER.get(right.connectorId) ?? 99));
  const visibleEntries = entries.filter(item =>
    `${item.name} ${item.connectorId} ${item.description}`.toLowerCase().includes(search.trim().toLowerCase()));

  async function changeConnection(connection: Connection, action: "connect" | "revoke") {
    setChanging(true);
    setConnectionError("");
    try {
      const target = encodeURIComponent(connection.target_id);
      const connector = encodeURIComponent(connection.connector_id);
      const saved = await post<Connection>(base + "/connectors/instances/" + connector + "/" + target + "/" + action);
      setConnections(items => items.map(item => item.id === connection.id ? saved : item));
    } catch (error) { setConnectionError(failureMessage(error)); }
    finally { setChanging(false); }
  }

  async function revokeCredential(connection: Connection) {
    setChanging(true);
    setConnectionError("");
    setHealth({});
    try {
      await put(base + "/connectors/credentials/" + encodeURIComponent(connection.connector_id) + "/" +
        encodeURIComponent(connection.target_id), { secret: null });
      setConnections(await load<Connection[]>(base + "/connectors/instances?include_all=true"));
    } catch (error) { setConnectionError(failureMessage(error)); }
    finally { setChanging(false); }
  }

  async function changeAccount(account: DirectAccount, action: "revoke") {
    setChanging(true);
    setConnectionError("");
    try {
      await post(base + "/connections/v31/" + encodeURIComponent(account.connection_id) + "/" + action);
      await refreshAccounts();
      setManaged("");
    } catch (error) { setConnectionError(failureMessage(error)); }
    finally { setChanging(false); }
  }

  async function rotateAccount(event: FormEvent<HTMLFormElement>, account: DirectAccount) {
    event.preventDefault();
    const newSecret = String(new FormData(event.currentTarget).get("new_secret") ?? "");
    if (!newSecret) return;
    setChanging(true);
    setConnectionError("");
    try {
      await post(base + "/connections/v31/" + encodeURIComponent(account.connection_id) + "/rotate", { new_secret: newSecret });
      await refreshAccounts();
    } catch (error) { setConnectionError(failureMessage(error)); }
    finally { setChanging(false); }
  }

  async function checkHealth(connection: Connection) {
    setConnectionError("");
    setCheckingHealth(true);
    try {
      const path = base + "/connectors/instances/" + encodeURIComponent(connection.connector_id) + "/" +
        encodeURIComponent(connection.target_id) + "/health";
      const observed = await load<ConnectionHealth>(path);
      setHealth(items => ({ ...items, [connection.id]: observed }));
    } catch (error) { setConnectionError(failureMessage(error)); }
    finally { setCheckingHealth(false); }
  }

  async function inspectDevice(id: string, action: "inventory" | "snapshot") {
    setChecking(true);
    setDeviceError("");
    setInventory(undefined);
    setSnapshot(undefined);
    const endpoint = base + "/connectors/local-agent/" + encodeURIComponent(id) + "/" + action;
    try {
      if (action === "inventory") setInventory(await load<Inventory>(endpoint));
      else setSnapshot(await load<Snapshot>(endpoint));
    }
    catch (error) { setDeviceError(failureMessage(error)); }
    finally { setChecking(false); }
  }

  async function focusedProjectProvision(event: FormEvent<HTMLFormElement>, connector: CatalogConnector) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const project = String(fields.get("project") ?? "");
    if (!project) { setFocusedError("Select a project for this connector."); return; }
    setFocusedBusy(true);
    setFocusedError("");
    try {
      let reference = String(fields.get("reference") ?? "").trim();
      const secret = String(fields.get("secret") ?? "");
      const secretField = form.elements.namedItem("secret");
      if (secretField instanceof HTMLInputElement) secretField.value = "";
      if (secret && reference) throw new Error("Choose an existing credential reference or enter a new credential.");
      const encodedConnector = encodeURIComponent(connector.connector_id);
      const encodedTarget = encodeURIComponent(project);
      if (secret) {
        const saved = await put<{ credential_ref: string }>(base + "/connectors/credentials/" + encodedConnector + "/" + encodedTarget, { secret });
        reference = saved.credential_ref;
      }
      await post<Connection>(base + "/connectors/instances/" + encodedConnector + "/" + encodedTarget + "/connect",
        reference ? { credential_ref: reference } : {});
      setSetup(undefined);
      changeTab("connected");
      await refreshAccounts();
    } catch (error) { setFocusedError(failureMessage(error)); }
    finally { setFocusedBusy(false); }
  }

  async function focusedAccountProvision(event: FormEvent<HTMLFormElement>, provider: DirectProviderMetadata) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const displayName = String(fields.get("display_name") ?? "").trim();
    const scope = String(fields.get("scope") ?? "PERSONAL");
    const projectId = String(fields.get("project") ?? "");
    const secret = provider.fields.secret.supported ? String(fields.get("secret") ?? "") : "";
    const resource = provider.fields.resource.supported ? String(fields.get("resource") ?? "").trim() : "";
    if (!displayName) { setFocusedError("Enter an account name."); return; }
    if (scope !== "PERSONAL" && !projectId) { setFocusedError("Select a project for project or organization scope."); return; }
    if (provider.fields.secret.required && !secret) { setFocusedError("Provide a scoped credential."); return; }
    if (provider.fields.resource.required && !resource) { setFocusedError("Provide an authorized resource."); return; }
    const payload: Record<string, unknown> = {
      provider_id: provider.provider_id,
      display_name: displayName,
      ownership_scope: scope,
      project_id: scope === "PERSONAL" ? null : projectId,
      route: provider.route,
      auth_strategy: provider.canonical_auth_strategy,
    };
    if (provider.fields.secret.supported) payload.secret = secret || null;
    if (provider.fields.resource.supported) payload.resources = resource ? [resource] : [];
    setFocusedBusy(true);
    setFocusedError("");
    try {
      await post(base + "/connections/v31", payload);
      setSetup(undefined);
      changeTab("connected");
      await refreshAccounts();
    } catch (error) { setFocusedError(failureMessage(error)); }
    finally { setFocusedBusy(false); }
  }

  async function provision(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedDefinition) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const project = String(fields.get("project") ?? "");
    const connector = encodeURIComponent(selectedDefinition.connector_id);
    const target = encodeURIComponent(project);
    const credentials = base + "/connectors/credentials/" + connector + "/" + target;
    const endpoint = base + "/connectors/instances/" + connector + "/" + target;
    setChanging(true);
    setConnectionError("");
    setHealth({});
    try {
      let reference = String(fields.get("reference") ?? "").trim();
      const secret = String(fields.get("secret") ?? "");
      const secretField = form.elements.namedItem("secret");
      if (secretField instanceof HTMLInputElement) secretField.value = "";
      if (secret && reference) throw new Error("Choose a credential reference or enter a new credential.");
      if (secret) {
        const saved = await put<{ credential_ref: string }>(credentials, { secret });
        reference = saved.credential_ref;
      }
      await post<Connection>(endpoint + "/connect", reference ? { credential_ref: reference } : {});
    } catch (error) {
      setConnectionError(failureMessage(error));
    } finally {
      try { setConnections(await load<Connection[]>(base + "/connectors/instances?include_all=true")); }
      catch (error) { setConnectionError(failureMessage(error)); }
      setChanging(false);
    }
  }

  const connectedTotal = accounts.filter(item => item.status === "CONNECTED" && item.verified_at).length
    + projectConnectors.filter(item => item.status === "active" && item.availability === "available" && item.last_verified_at).length
    + (broker?.provider === "openconnector" && ocStatus?.github_connected ? 1 : 0);
  const brokerGitHubConnected = broker?.provider === "openconnector" && Boolean(ocStatus?.github_connected);
  function openAccount(provider: DirectProviderMetadata, additional = false) {
    setAdditionalAccount(additional);
    setFocusedError("");
    if (SIGN_IN_PROVIDERS.has(provider.provider_id)) {
      setAuthorization(provider);
      setSetup(undefined);
    } else {
      setAuthorization(undefined);
      setSetup({ kind: "account", provider });
    }
  }
  function switchTab(next: "discover" | "connected") {
    setAuthorization(undefined);
    setSetup(undefined);
    setConnectionError("");
    if (next === "connected") setAdvancedOpen(false);
    changeTab(next);
  }
  return <div className="workspace-sections connections-view">
    <div className="section-row connector-controls">
    <div className="apps-tabs" role="group" aria-label="Connector views">
      <button className="ghost" aria-pressed={tab === "discover"} onClick={() => switchTab("discover")}>Discover</button>
      <button className="ghost" aria-pressed={tab === "connected"} onClick={() => switchTab("connected")}>Connected</button>
    </div>
    {owner && <button type="button" className="ghost" aria-expanded={advancedOpen} aria-pressed={advancedOpen} onClick={() => setPopup("mcp")}><WorkspaceIcon name="plus" /> Custom app</button>}
    </div>
    {authorization && <AccountAuthorization key={`${authorization.provider_id}:${additionalAccount}`} base={base} provider={authorization.provider_id}
      additional={additionalAccount} composioAvailable={composioGithubReady}
      name={authorization.display_name} configured={authOptions ? Boolean(authOptions[authorization.provider_id]) : undefined}
      close={() => setAuthorization(undefined)} connected={authorized} />}
    {tab === "connected" && <section className="stack" aria-label="Connected accounts" aria-busy={!accountsReady && !connectionError}>
      <div className="section-row">
        <h2>Connected accounts</h2>
        <div className="row">
          {accountsReady && <small className="muted">{connectedTotal} verified</small>}
          <button className="ghost" type="button"
            onClick={() => void refreshAccounts().catch(error => setConnectionError(failureMessage(error)))}>Refresh</button>
        </div>
      </div>
      {connectionError && <p role="alert">{connectionError}</p>}
      {brokerGitHubConnected && <div className="tool-list">
        <ToolRow logo="github" mark="GH" name="GitHub" about={`Reads your repositories and opens pull requests you approve. Through Open Connector (${broker?.self_hosted ? "self-hosted" : "cloud"}).`}
          state="Connected" tone="success" actions={<button type="button" className="ghost" disabled={ocBusy}
            onClick={() => void refreshOpenConnector()}>Refresh status</button>} />
      </div>}
      {!accountsReady || (!brokerChecked && accounts.length + projectConnectors.length === 0) ? !connectionError && <p role="status">Loading connected accounts…</p>
        : accounts.length + projectConnectors.length === 0 && !brokerGitHubConnected
        ? <div className="row"><p className="muted">No accounts connected yet.</p>
          <button className="ghost" type="button" onClick={() => changeTab("discover")}>Find an app</button></div>
        : accounts.length + projectConnectors.length === 0 ? null
        : <div className="app-grid">
          {accounts.map(item => <div key={item.connection_id} className="account-card">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <strong>{providerLabel(item.provider_id)}</strong>
              <small className="muted">{item.ownership_scope === "PERSONAL" ? "Personal" : item.ownership_scope?.toLowerCase() ?? "Personal"}</small>
            </div>
            <div className="muted">{item.display_name}</div>
            <small>{item.status === "REVOKED" ? "Revoked"
              : item.status === "CONNECTED" && item.verified_at ? "Connected"
              : ["CONNECTED", "VERIFICATION_PENDING"].includes(item.status) ? "Verification pending"
              : item.status.replaceAll("_", " ").toLowerCase()}</small>
            {(owner || (userId && item.owner_id === userId)) && <div className="row">
              <button className="ghost" disabled={changing} aria-expanded={managed === item.connection_id}
                onClick={() => setManaged(managed === item.connection_id ? "" : item.connection_id)}>Manage</button>
              {item.status !== "REVOKED" && <button disabled={changing}
                onClick={() => void changeAccount(item, "revoke")}>Disconnect</button>}
              {item.status === "REVOKED" && <button disabled={changing || directProvidersLoading}
                onClick={() => {
                  const provider = directProviders.find(candidate => candidate.provider_id === item.provider_id);
                  if (provider) openAccount(provider);
                  else setConnectionError(directProviderError || "Provider metadata is unavailable; retry loading providers.");
                }}>Reconnect</button>}
              {item.auth_strategy === "oauth2_pkce" && item.status === "CONNECTED" && <button type="button" disabled={changing || directProvidersLoading} onClick={() => {
                const provider = directProviders.find(candidate => candidate.provider_id === item.provider_id);
                if (provider) openAccount(provider);
                else setConnectionError(directProviderError || "Provider metadata is unavailable; retry loading providers.");
              }}>Reauthorize</button>}
              {item.auth_strategy === "oauth2_pkce" && item.provider_id === "github" && item.owner_id === userId
                && <button type="button" disabled={changing || directProvidersLoading} onClick={() => {
                  const provider = directProviders.find(candidate => candidate.provider_id === "github");
                  if (provider) openAccount(provider, true);
                  else setConnectionError(directProviderError || "GitHub provider metadata is unavailable; retry loading providers.");
                }}>Connect another GitHub account</button>}
            </div>}
            {managed === item.connection_id && <div className="account-manage stack">
              <dl>
                <dt>Scope</dt><dd>{item.ownership_scope ?? "PERSONAL"}</dd>
                <dt>Health</dt><dd>{item.verified_at ? item.health_status ?? "Unknown" : "Unverified"}</dd>
                {item.provider_id !== "github" && <><dt>Resources</dt><dd>{item.authorized_resources?.length ? item.authorized_resources.join(", ") : "None granted"}</dd></>}
              </dl>
              {item.auth_strategy === "oauth2_pkce" && item.provider_id === "github" && item.status === "CONNECTED"
                && item.owner_id === userId && <GitHubAccountResources key={item.connection_id} base={base} connectionId={item.connection_id} />}
              {item.auth_strategy === "oauth2_pkce" && item.provider_id === "gitlab" && item.status === "CONNECTED" && <>
                <button onClick={() => void load<{ id: number; name: string }[]>(base + "/account-authorization/gitlab/projects")
                  .then(setGitlabProjects).catch(error => setConnectionError(failureMessage(error)))}>List GitLab projects</button>
                {gitlabProjects && (gitlabProjects.length ? <ul>{gitlabProjects.map(project => <li key={project.id}>{project.name}</li>)}</ul>
                  : <p>No member projects returned.</p>)}
              </>}
              {item.credential_ref && item.auth_strategy !== "oauth2_pkce" && item.status !== "REVOKED" && <form className="row" onSubmit={event => void rotateAccount(event, item)}>
                <label>Rotate credential <input name="new_secret" type="password" autoComplete="new-password" minLength={12} required /></label>
                <button disabled={changing}>Rotate</button>
              </form>}
            </div>}
          </div>)}
          {projectConnectors.map(item => <div key={item.id} className="account-card">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <strong>{providerLabel(item.connector_id)}</strong>
              <small className="muted">Project</small>
            </div>
            <div className="muted">{item.label}</div>
            <small>{item.status === "revoked" ? "Revoked"
              : item.availability !== "available" ? "Unavailable"
              : item.last_verified_at ? "Connected" : "Verification pending"}</small>
            {owner && <div className="row">
              <button className="ghost" disabled={changing} aria-expanded={managed === item.id}
                onClick={() => { setManaged(managed === item.id ? "" : item.id); setAdvancedOpen(true); }}>Manage</button>
              {item.status === "active"
                ? <button disabled={changing} onClick={() => void changeConnection(item, "revoke")}>Disconnect</button>
                : <button disabled={changing} onClick={() => void changeConnection(item, "connect")}>Reconnect</button>}
            </div>}
          </div>)}
        </div>}
    </section>}

    {(tab === "connected" || !brokerGitHubConnected) && owner && broker?.provider === "openconnector" && broker.status === "configured" &&
      <GitHubAppRepositories key={base} base={base} refresh={refresh} openChat={openChat} />}
    {tab === "connected" && owner && projects.length > 0 && <section className="tool-section" aria-label="Tools on this computer">
      <h2>Tools on this computer</h2>
      <p className="muted">Each one starts only after you approve it, and can only be reached from this computer.</p>
      <div className="tool-list">
        <ModelTracking base={base} project={projects[0].id} />
        <Monitoring base={base} project={projects[0].id} />
        <SlackAlerts base={base} project={projects[0].id} />
        <ToolRow mark="AWS" name="Your own server" about="Put your app online on one server in your AWS account.">
          <AppServer base={base} project={projects[0].id} connected={false} onChange={() => undefined} />
        </ToolRow>
      </div>
    </section>}

    {broker && (tab === "connected" || !brokerGitHubConnected) && (brokerGitHubConnected
      ? <details className="connection-settings"><summary>GitHub connection settings</summary>
        <section className="card stack" aria-label="Active integration broker" data-testid="active-integration-broker">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
        <div className="row">
          <strong>{broker.provider === "openconnector" ? (broker.self_hosted ? "Open Connector (Self-Hosted)" : "Open Connector (Cloud)") : "Composio (Managed)"}</strong>
          <span className={`pill ${broker.status === "configured" ? "success" : "warn"}`}>{broker.status}</span>
          {broker.provider === "openconnector" && <span className="pill">{broker.self_hosted ? "self-hosted" : "cloud"}</span>}
          {broker.provider === "openconnector" && ocStatus && <span className={`pill ${ocStatus.github_connected ? "success" : ocStatus.github_ready ? "info" : "warn"}`}>
            {ocStatus.github_connected ? "GitHub connected" : ocStatus.github_ready ? "GitHub ready" : "GitHub Auth Config needed"}
          </span>}
        </div>
        {broker.provider === "openconnector" && broker.status === "configured" && <div className="row">
          <button type="button" className="primary" disabled={ocBusy} onClick={() => void connectGitHubViaOpenConnector()}>
            {ocStatus?.github_connected ? "Reconnect GitHub" : "Connect GitHub"}
          </button>
          <button type="button" className="ghost" disabled={ocBusy} onClick={() => void refreshOpenConnector()}>
            {ocBusy ? "Checking…" : "Refresh status"}
          </button>
        </div>}
      </div>
      <small className="muted">
        {broker.base_url ? <>Endpoint: <code>{broker.base_url}</code> · </> : null}
        {ocStatus?.reason || broker.reason}
      </small>
      {ocNotice && <p role="status">{ocNotice}</p>}
      {ocError && <p role="alert">{ocError}</p>}
      {broker.provider === "openconnector" && ocStatus && !ocStatus.github_ready && <small className="muted">
        One-time setup: in <a href="https://openconnector.dev" target="_blank" rel="noopener noreferrer">Open Connector</a>, open your project → <strong>Auth Configs</strong> → add a <strong>GitHub</strong> Auth Config (OAuth or GitHub App, read-only <code>read:user</code> + <code>repo</code>), then click <strong>Refresh status</strong> and <strong>Connect GitHub</strong>.
      </small>}
    </section>
      </details>
      : <section className="card stack" aria-label="Active integration broker" data-testid="active-integration-broker">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
        <div className="row">
          <strong>{broker.provider === "openconnector" ? (broker.self_hosted ? "Open Connector (Self-Hosted)" : "Open Connector (Cloud)") : "Composio (Managed)"}</strong>
          <span className={`pill ${broker.status === "configured" ? "success" : "warn"}`}>{broker.status}</span>
          {broker.provider === "openconnector" && <span className="pill">{broker.self_hosted ? "self-hosted" : "cloud"}</span>}
          {broker.provider === "openconnector" && ocStatus && <span className={`pill ${ocStatus.github_connected ? "success" : ocStatus.github_ready ? "info" : "warn"}`}>
            {ocStatus.github_connected ? "GitHub connected" : ocStatus.github_ready ? "GitHub ready" : "GitHub Auth Config needed"}
          </span>}
        </div>
        {broker.provider === "openconnector" && broker.status === "configured" && <div className="row">
          <button type="button" className="primary" disabled={ocBusy} onClick={() => void connectGitHubViaOpenConnector()}>
            {ocStatus?.github_connected ? "Reconnect GitHub" : "Connect GitHub"}
          </button>
          <button type="button" className="ghost" disabled={ocBusy} onClick={() => void refreshOpenConnector()}>
            {ocBusy ? "Checking…" : "Refresh status"}
          </button>
        </div>}
      </div>
      <small className="muted">
        {broker.base_url ? <>Endpoint: <code>{broker.base_url}</code> · </> : null}
        {ocStatus?.reason || broker.reason}
      </small>
      {ocNotice && <p role="status">{ocNotice}</p>}
      {ocError && <p role="alert">{ocError}</p>}
      {broker.provider === "openconnector" && ocStatus && !ocStatus.github_ready && <small className="muted">
        One-time setup: in <a href="https://openconnector.dev" target="_blank" rel="noopener noreferrer">Open Connector</a>, open your project → <strong>Auth Configs</strong> → add a <strong>GitHub</strong> Auth Config (OAuth or GitHub App, read-only <code>read:user</code> + <code>repo</code>), then click <strong>Refresh status</strong> and <strong>Connect GitHub</strong>.
      </small>}
    </section>)}

    {tab === "discover" && <section className="stack apps-directory" aria-label="Discover connectors">
      {connectionError && <p role="alert">{connectionError}</p>}
      {directProviderError && <div className="row banner error" role="alert"><span>Connector directory could not be refreshed. {directProviderError}</span><button type="button" className="ghost" onClick={() => void refreshDirectProviders()}>Retry</button></div>}
      {directProvidersLoading && <p role="status">{directProviders.length ? "Refreshing connector directory…" : "Loading connector directory…"}</p>}
      <label className="app-search"><span className="sr-only">Search connectors</span><input type="text" role="searchbox" name="connector-filter-query" autoComplete="off" aria-autocomplete="none" data-lpignore="true" data-1p-ignore="true" readOnly onFocus={event => { event.currentTarget.readOnly = false; }} onPointerDown={event => { event.currentTarget.readOnly = false; }} value={search}
        onChange={event => setSearch(event.target.value)} placeholder="Search connectors" /></label>
      <div className="app-grid">
        {visibleEntries.map(item => {
          const canConnect = item.action !== "planned" && (owner || SIGN_IN_PROVIDERS.has(item.connectorId));
          const tile = <><AppMark id={item.connectorId} name={item.name} category={item.category} /><span className="app-tile-name">{item.name}</span>
            <span className="app-tile-description">{item.description}</span></>;
          return <article key={item.key} className="app-tile" aria-label={item.name}>
            {item.connectorId === "github" && brokerGitHubConnected
              ? <button type="button" className="app-tile-link" aria-label="View GitHub connection" onClick={() => switchTab("connected")}>
                {tile}<small className="pill success">Connected</small></button>
              : canConnect ? <button type="button" className="app-tile-link" aria-label={`${item.action === "guided" ? "Set up" : "Connect"} ${item.name}`}
              onClick={() => {
                if (item.action === "guided" || item.connectorId === "ssh") guide(item.connectorId);
                else if (item.connectorId === "mcp") setPopup("mcp");
                else if (item.connectorId === "local_agent") setPopup("local_agent");
                else if (item.setup?.kind === "account") openAccount(item.setup.provider);
                else { setAuthorization(undefined); setSetup(item.setup); setFocusedError(""); }
              }}>{tile}<WorkspaceIcon name="next" /></button>
              : <div className="app-tile-link">{tile}<small>{item.action === "planned" ? "Planned" : "Owner access required"}</small></div>}
          </article>;
        })}
        {visibleEntries.length === 0 && !directProvidersLoading && !directProviderError && <p role="status">
          {search.trim() ? "No connectors match this search." : "No connectors are available in the directory."}</p>}
      </div>
    </section>}

    {setup && <Modal label={setup.kind === "account" ? "Configure " + setup.provider.display_name : "Configure " + setup.connector.name}
      onClose={() => setSetup(undefined)}><section className="stack">
      <h2>{setup.kind === "account" ? setup.provider.display_name : setup.connector.name}</h2>
      <p className="muted">{setup.kind === "account"
        ? "Connect this account once. Personal accounts are private to you; project and organization scope is explicit."
        : "This connector requires provider configuration bound to one authorized project."}</p>
      {focusedError && <p role="alert">{focusedError}</p>}
      {setup.kind === "account"
        ? <form className="stack" onSubmit={event => void focusedAccountProvision(event, setup.provider)}>
          <label>Account name <input name="display_name" required maxLength={80} placeholder="e.g. My GitHub account" /></label>
          <label>Ownership
            <select name="scope" defaultValue="PERSONAL">
              <option value="PERSONAL">Personal (only me)</option>
              <option value="PROJECT">Project</option>
              <option value="ORGANIZATION">Organization</option>
            </select>
          </label>
          <label>Project (required for project or organization scope)
            <select name="project" defaultValue="">
              <option value="">Not project-scoped</option>
              {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
            </select>
          </label>
          {setup.provider.fields.resource.supported && <label>Authorized resource
            <input name="resource" maxLength={200} placeholder={setup.provider.fields.resource.placeholder || "e.g. org/repo"}
              required={setup.provider.fields.resource.required} />
          </label>}
          {setup.provider.fields.secret.supported && <label>Scoped credential
            <input name="secret" type="password" autoComplete="new-password"
              placeholder={setup.provider.fields.secret.placeholder || "Stored in broker"}
              required={setup.provider.fields.secret.required} />
          </label>}
          <p className="muted">{setup.provider.auth_hint}.</p>
          <div className="row">
            <button className="primary" disabled={focusedBusy}>Connect account</button>
            <button type="button" disabled={focusedBusy} onClick={() => setSetup(undefined)}>Cancel</button>
          </div>
        </form>
        : <form className="stack" onSubmit={event => void focusedProjectProvision(event, setup.connector)}>
          <label>Project
            <select name="project" required defaultValue="">
              <option value="" disabled>Select a project</option>
              {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
            </select>
          </label>
          {selectedMcp && <details>
            <summary>Review MCP server and tool schema</summary>
            <p>{selectedMcp.server_identity} · v{selectedMcp.server_version} · {selectedMcp.transport} · {selectedMcp.protocol_revision}</p>
            <p>{selectedMcp.tool_name} · Read-only · Workspace session</p>
            <h3>Tool input</h3>
            <pre className="patch-content" tabIndex={0}>{JSON.stringify(selectedMcp.input_schema, null, 2)}</pre>
            <h3>Tool result</h3>
            <pre className="patch-content" tabIndex={0}>{JSON.stringify(selectedMcp.output_schema, null, 2)}</pre>
          </details>}
          {setup.connector.provisioning?.credential_reference_required && <div className="stack">
            <label>Existing credential reference<input name="reference" autoComplete="off" /></label>
            <label>New or replacement credential<input type="password" name="secret" autoComplete="new-password" minLength={12} maxLength={512} /></label>
          </div>}
          <div className="row">
            <button className="primary" disabled={focusedBusy}>Connect project</button>
            <button type="button" disabled={focusedBusy} onClick={() => setSetup(undefined)}>Cancel</button>
          </div>
        </form>}
    </section></Modal>}

    {popup === "mcp" && <Modal label="Add a custom app" onClose={() => setPopup("")}>
      <SelfServiceConnections base={base} projects={projects} only="mcp" />
    </Modal>}
    {popup === "local_agent" && <Modal label="Local agent" onClose={() => setPopup("")}><section className="stack">
      <h2>Local agent</h2>
      <p>A local agent lets MercurivOps read from another computer that you enroll.</p>
      <p className="muted">{devices.length ? `Enrolled devices: ${devices.map(item => item.label).join(", ")}` : "No enrolled devices."}</p>
    </section></Modal>}

    <details className="card stack" aria-label="Advanced settings" open={advancedOpen}
      onToggle={event => setAdvancedOpen(event.currentTarget.open)}>
      <summary>Advanced settings</summary>
      <p className="muted">Provider-specific configuration, knowledge search, local agents, custom MCP onboarding and model routing.</p>
      <ConnectorConnections base={base} repositories={repositories} owner={owner} load={load} post={post} />
      <section className="card stack" aria-label="Project connectors">
        <h2>Project connectors</h2>
        {projectConnectors.length === 0 ? <p className="muted">No project connectors provisioned.</p>
          : projectConnectors.map(item => <div className="data-row" key={item.id}>
            <div className="stack">
              <strong>{item.label}</strong>
              <small>{projects.find(project => project.id === item.target_id)?.name ?? item.target_id}
                {item.connector_version && " · v" + item.connector_version}</small>
              <span>{item.status === "revoked" ? "Revoked" : item.availability === "available" ? "Available" : "Unavailable"}</span>
              {item.credential_required && <small>Workspace credential required</small>}
              {item.maturity && <small>Verification maturity {item.maturity}</small>}
              {item.capabilities.map(capability => <code key={capability}>{capability}</code>)}
              {item.permissions?.map(permission => <small key={permission}>{permission}</small>)}
              {catalog.find(definition => definition.connector_id === item.connector_id)?.reviewed_mcp &&
                item.availability === "available" && <small>Reviewed read-only tool</small>}
              {health[item.id] && <small role="status">
                {health[item.id].state.replaceAll("_", " ")} · checked {new Date(health[item.id].checked_at * 1000).toLocaleTimeString()}
              </small>}
            </div>
            <button disabled={checkingHealth} onClick={() => void checkHealth(item)}>Check health</button>
            {owner && <button disabled={changing}
              onClick={() => void changeConnection(item, item.status === "active" ? "revoke" : "connect")}>
              {item.status === "active" ? "Revoke access" : "Reconnect"}
            </button>}
            {owner && item.credential_required && <button disabled={changing}
              onClick={() => void revokeCredential(item)}>Revoke credential</button>}
          </div>)}
      </section>
      {owner && projects.length > 0 && projectDefinitions.length > 0 && <section className="card stack">
        <h2>Provision project connector</h2>
        <form className="stack" onSubmit={provision}>
          <label>Connector definition
            <select required value={selectedConnector} onChange={event => setSelectedConnector(event.target.value)}>
              <option value="">Select a connector</option>
              {projectDefinitions.map(item => <option key={item.connector_id} value={item.connector_id}>{item.name} · v{item.version}</option>)}
            </select>
          </label>
          <label>Approved project
            <select name="project" required defaultValue="">
              <option value="">Select a project</option>
              {projects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>
          {formMcp && <details>
            <summary>Review MCP server and tool schema</summary>
            <p>{formMcp.server_identity} · v{formMcp.server_version} · {formMcp.transport} · {formMcp.protocol_revision}</p>
            <p>{formMcp.tool_name} · Read-only · Workspace session</p>
            <h3>Tool input</h3>
            <pre className="patch-content" tabIndex={0}>{JSON.stringify(formMcp.input_schema, null, 2)}</pre>
            <h3>Tool result</h3>
            <pre className="patch-content" tabIndex={0}>{JSON.stringify(formMcp.output_schema, null, 2)}</pre>
          </details>}
          {selectedDefinition?.provisioning?.credential_reference_required && <div className="stack">
            <label>Existing credential reference<input name="reference" autoComplete="off" /></label>
            <label>New or replacement credential<input type="password" name="secret" autoComplete="new-password" minLength={12} maxLength={512} /></label>
          </div>}
          <button className="primary" disabled={changing}>Connect project</button>
        </form>
      </section>}
      <section className="card stack">
        <h2>Stored knowledge</h2>
        {knowledge && <div className="data-row">
          <p role="status">{knowledge.status === "revoked" ? "Knowledge search access revoked"
            : knowledge.availability === "available" ? "Knowledge search available" : "Knowledge search unavailable"}</p>
          {owner && (knowledge.status === "active"
            ? <button disabled={changing} onClick={() => void changeConnection(knowledge, "revoke")}>Revoke knowledge search</button>
            : <button disabled={changing} onClick={() => void changeConnection(knowledge, "connect")}>Enable knowledge search</button>)}
        </div>}
      </section>
      <section className="card stack">
        <h2>Local agents</h2>
        {deviceError && <p role="alert">{deviceError}</p>}
        {devices.length > 0
          ? devices.map(item => <div className="data-row" key={item.id}><strong>{item.label}</strong>
            <span>{item.status === "active" ? "Enrolled" : item.status === "revoked" ? "Revoked" : "Enroll again"}
              {item.last_verified_at ? " · last seen " + new Date(item.last_verified_at * 1000).toLocaleString() : ""}
            </span>
            {item.approval_required_capabilities?.map(capability =>
              <small key={capability}>{capability} · Owner approval required</small>)}
            {item.availability === "available" && <div className="row">
              <button disabled={checking} onClick={() => void inspectDevice(item.target_id, "inventory")}>Read device inventory</button>
              {item.capabilities.includes("local-agent.project.snapshot") && <button disabled={checking}
                onClick={() => void inspectDevice(item.target_id, "snapshot")}>Read project snapshot</button>}
            </div>}</div>)
          : <p className="muted">No enrolled devices.</p>}
        {inventory && <p role="status">{inventory.name} · agent {inventory.agent_version}
          {inventory.capabilities.length > 0 && " · advertised capabilities: " + inventory.capabilities.join(", ")}</p>}
        {snapshot && <div className="stack" role="status">
          <p>Snapshot recorded {new Date(snapshot.snapshot_at * 1000).toLocaleString()}</p>
          {snapshot.paths.length > 0
            ? <ul>{snapshot.paths.map(path => <li key={path}><code>{path}</code></li>)}</ul>
            : <p>No files recorded.</p>}
        </div>}
      </section>
      <SelfServiceConnections base={base} projects={projects} hideMcp={popup === "mcp"} />
      <section className="card stack">
        <h2>Research provider catalogue</h2>
        {providerError ? <p role="alert">{providerError}</p> : providers.map(item =>
          <div className="data-row" key={item.provider_id}>
            <strong>{item.provider_id}</strong>
            <span>{item.configured_available ? "Configured" : "Configuration required"} · {item.category.replaceAll("_", " ")}</span>
          </div>)}
      </section>
    </details>
  </div>;
}

export type Theme = "system" | "light" | "dark";

export function SettingsView({ base, workspace, theme, setTheme, createWorkspace }: {
  base: string; workspace: Workspace; theme: Theme; setTheme: (theme: Theme) => void;
  createWorkspace: (name: string) => Promise<void>;
}) {
  const [panel, setPanel] = useState<"infrastructure" | "readiness" | "ecosystem" | null>(null);
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [model, setModel] = useState("");
  const [renamed, setRenamed] = useState("");
  const owner = workspace.role === "owner";
  return <div className="workspace-sections">
    <section className="card stack">
      <h2>Display & theme</h2>
      <p className="section-desc">Choose how MercurivOps follows your system appearance or stays fixed.</p>
      <label className="standalone-field">Appearance
        <select value={theme} onChange={event => setTheme(event.target.value as Theme)}>
          <option value="system">System</option><option value="light">Light</option><option value="dark">Dark</option>
        </select>
      </label>
    </section>
    <section className="card stack">
      <h2>Workspaces</h2>
      <div className="stack">
        <p className="section-desc">Current workspace</p>
        <p>{workspace.name} · {workspace.role}</p>
        {owner && <form className="stack" onSubmit={event => {
          event.preventDefault();
          const name = String(new FormData(event.currentTarget).get("name") || "").trim();
          if (!name || creating) return;
          setCreating(true); setError("");
          void request(base, { name }, "PATCH").then(() => {
            setRenamed("Workspace renamed."); window.dispatchEvent(new Event("mercurivops-workspaces-changed"));
          }).catch(error => setError(failureMessage(error))).finally(() => setCreating(false));
        }}>
          <label>New workspace name<input name="name" defaultValue={workspace.name} maxLength={80} required /></label>
          <button disabled={creating}>Rename workspace</button>
        </form>}
        {renamed && <p role="status">{renamed}</p>}
      </div>
      <div className="stack">
        <p className="section-desc">Create workspace</p>
        <form className="stack" onSubmit={async event => {
          event.preventDefault();
          const fields = new FormData(event.currentTarget);
          setCreating(true);
          setError("");
          try { await createWorkspace(String(fields.get("name") || "").trim()); }
          catch (error) { setError(failureMessage(error)); }
          finally { setCreating(false); }
        }}>
          <label>Workspace name<input name="name" required maxLength={80} /></label>
          <button disabled={creating}>Create workspace</button>
        </form>
      </div>
      {error && <p role="alert">{error}</p>}
    </section>
    <details className="card stack">
      <summary aria-label="Model settings">Model settings{model ? ` · ${model}` : ""}</summary>
      <ModelSettings base={base} owner={owner} blocked={false} load={load} save={put} onActive={setModel} />
    </details>
    <details className="card stack" open={panel !== null || undefined}>
      <summary>Administration</summary>
      <div className="row">
        <button aria-pressed={panel === "infrastructure"} onClick={() => setPanel("infrastructure")}>Infrastructure plans</button>
        <button aria-pressed={panel === "readiness"} onClick={() => setPanel("readiness")}>Governance and audit</button>
        <button aria-pressed={panel === "ecosystem"} onClick={() => setPanel("ecosystem")}>API access and integrations</button>
      </div>
    {panel === "infrastructure" && <CloudPanel base={base} owner={owner} repositoryId="" load={load} post={post} />}
    {panel === "readiness" && <ReadinessPanel base={base} owner={owner} load={load} save={put} />}
    {panel === "ecosystem" && <EcosystemPanel base={base} owner={owner} workspaceId={workspace.id} load={load} post={post} />}
    </details>
  </div>;
}

export function AutomationsView({ base, owner }: { base: string; owner: boolean }) {
  return <OperationsPanel base={base} owner={owner} load={load} post={post} />;
}
