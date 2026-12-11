"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import CiReview from "../../app/ci-review";
import ConnectorConnections from "../../app/connector-connections";
import ModelSettings from "../../app/model-settings";
import { CloudPanel, OperationsPanel } from "../../app/phase3-cloud";
import ReadinessPanel from "../../app/phase4-readiness";
import EcosystemPanel from "../../app/phase5-ecosystem";
import { failureMessage, load, loadOrPost, post, Project, put, Repository, Workspace } from "../../lib/workspace-api";
import { SelfServiceConnections } from "./self-service-connections";
import { MageExecutions } from "./mage-executions";
import { providerLabel } from "./chat-tools";

type ViewProps = { base: string; repositories: Repository[]; owner: boolean };

export function ExecutionsView({ base, repositories, owner, repoId, choose, objective, projects, projectId, setProjectId }: ViewProps & {
  repoId: string; choose: (id: string) => void; objective?: string;
  projects: Project[]; projectId: string; setProjectId: (id: string) => void;
}) {
  const repo = repositories.find(item => item.id === repoId);
  return <div className="workspace-sections">
    <div className="status-band" aria-label="Execution status summary">
      <span className={["pill", repo ? (repo.needs_index ? "warn" : "success") : ""].filter(Boolean).join(" ")}>
        {repo ? (repo.needs_index ? "Repository refresh required" : "Repository indexed") : "No repository selected"}
      </span>
      <span className={["pill", projectId ? "success" : ""].filter(Boolean).join(" ")}>
        {projectId ? "Mage project selected" : "Awaiting project selection"}
      </span>
    </div>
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
  ownership_scope?: string; project_id?: string | null;
  status: string; health_status?: string; revision?: number; verified_at?: string | null;
  authorized_resources?: string[]; credential_ref?: string | null;
};

type DirectProvider = { connector_id: string; name: string; category: string; auth: string };
const DIRECT_PROVIDERS: DirectProvider[] = [
  { connector_id: "github", name: "GitHub", category: "Development", auth: "GitHub App or scoped personal access token" },
  { connector_id: "gitlab", name: "GitLab", category: "Development", auth: "Scoped API token" },
  { connector_id: "jenkins", name: "Jenkins", category: "Development", auth: "Jenkins API token" },
  { connector_id: "azure_devops", name: "Azure DevOps", category: "Development", auth: "Scoped API token" },
  { connector_id: "container_registry", name: "Container registry", category: "Cloud", auth: "Registry credential" },
  { connector_id: "ssh", name: "SSH server", category: "Infrastructure", auth: "Key or password" },
  { connector_id: "local_agent", name: "Local agent", category: "Infrastructure", auth: "Device enrollment" },
  { connector_id: "mcp", name: "Custom MCP server", category: "Custom MCP", auth: "Reviewed MCP transport" },
];

type Setup =
  | { kind: "account"; provider: DirectProvider }
  | { kind: "project"; connector: CatalogConnector };

export function ConnectionsView({ base, repositories, projects, owner }: ViewProps & { projects: Project[] }) {
  const [model, setModel] = useState("");
  const [connections, setConnections] = useState<Connection[]>([]);
  const [accounts, setAccounts] = useState<DirectAccount[]>([]);
  const [catalog, setCatalog] = useState<CatalogConnector[]>([]);
  const [providers, setProviders] = useState<ResearchProvider[]>([]);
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
  const [category, setCategory] = useState("All");
  const [setup, setSetup] = useState<Setup>();
  const [focusedBusy, setFocusedBusy] = useState(false);
  const [focusedError, setFocusedError] = useState("");
  const [managed, setManaged] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [selectedConnector, setSelectedConnector] = useState("");

  const refreshAccounts = useCallback(async () => {
    const [instances, direct] = await Promise.all([
      load<Connection[]>(base + "/connectors/instances?include_all=true"),
      load<{ connections: DirectAccount[] }>(base + "/connections/v31"),
    ]);
    setConnections(instances);
    setAccounts(direct.connections ?? []);
  }, [base]);

  useEffect(() => {
    let current = true;
    load<CatalogConnector[]>(base + "/connectors/catalog").then(items => { if (current) setCatalog(items); })
      .catch(error => { if (current) setConnectionError(failureMessage(error)); });
    load<{ providers: ResearchProvider[] }>(base + "/research/providers")
      .then(result => { if (current) setProviders(result.providers); })
      .catch(error => { if (current) setProviderError(failureMessage(error)); });
    refreshAccounts().catch(error => { if (current) setConnectionError(failureMessage(error)); });
    return () => { current = false; };
  }, [base, refreshAccounts]);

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

  type Entry = { key: string; name: string; category: string; version: string; auth: string;
    connectorId: string; setup: Setup };
  const entries: Entry[] = [
    ...DIRECT_PROVIDERS.map(provider => ({
      key: "account:" + provider.connector_id, name: provider.name, category: provider.category,
      version: "1.0.0", auth: provider.auth, connectorId: provider.connector_id,
      setup: { kind: "account", provider } as Setup,
    })),
    ...projectDefinitions.map(connector => ({
      key: "project:" + connector.connector_id, name: connector.name,
      category: categoryOf(connector.connector_id), version: connector.version,
      auth: connector.authentication_methods?.join(", ") || "Provider configuration",
      connectorId: connector.connector_id, setup: { kind: "project", connector } as Setup,
    })),
  ].filter((entry, index, all) => all.findIndex(item => item.connectorId === entry.connectorId) === index);
  const categories = ["All", ...Array.from(new Set(entries.map(item => item.category)))];
  const visibleEntries = entries.filter(item =>
    (category === "All" || item.category === category) &&
    (item.name.toLowerCase().includes(search.toLowerCase()) ||
      item.connectorId.toLowerCase().includes(search.toLowerCase())));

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
      await refreshAccounts();
    } catch (error) { setFocusedError(failureMessage(error)); }
    finally { setFocusedBusy(false); }
  }

  async function focusedAccountProvision(event: FormEvent<HTMLFormElement>, provider: DirectProvider) {
    event.preventDefault();
    const fields = new FormData(event.currentTarget);
    const displayName = String(fields.get("display_name") ?? "").trim();
    const scope = String(fields.get("scope") ?? "PERSONAL");
    const projectId = String(fields.get("project") ?? "");
    const secret = String(fields.get("secret") ?? "");
    const resource = String(fields.get("resource") ?? "").trim();
    if (!displayName) { setFocusedError("Enter an account name."); return; }
    if (scope !== "PERSONAL" && !projectId) { setFocusedError("Select a project for project or organization scope."); return; }
    if (!secret && !resource) { setFocusedError("Provide a scoped credential or an authorized resource."); return; }
    setFocusedBusy(true);
    setFocusedError("");
    try {
      await post(base + "/connections/v31", {
        provider_id: provider.connector_id,
        display_name: displayName,
        ownership_scope: scope,
        project_id: scope === "PERSONAL" ? null : projectId,
        route: provider.connector_id === "local_agent" ? "LOCAL_AGENT" : "DIRECT_PROVIDER",
        auth_strategy: provider.connector_id === "jenkins" ? "jenkins_api_token" : "github_app",
        secret: secret || null,
        resources: resource ? [resource] : [],
      });
      setSetup(undefined);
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
    + projectConnectors.filter(item => item.status === "active" && item.availability === "available" && item.last_verified_at).length;
  const cardStyle = { border: "1px solid rgba(0,0,0,0.08)", borderRadius: 10, padding: "10px 12px" } as const;

  return <div className="workspace-sections connections-view">
    <section className="card stack" aria-label="Connected accounts">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <h2>Connected accounts</h2>
        <div className="row">
          <small className="muted">{connectedTotal} verified</small>
          <button className="ghost" type="button"
            onClick={() => void refreshAccounts().catch(error => setConnectionError(failureMessage(error)))}>Refresh</button>
        </div>
      </div>
      {connectionError && <p role="alert">{connectionError}</p>}
      {accounts.length + projectConnectors.length === 0
        ? <p className="muted">No accounts connected yet. Connect a service once, then use it in Chat.</p>
        : <div style={{ display: "grid", gap: 8, gridTemplateColumns: "repeat(auto-fill, minmax(240px, 1fr))" }}>
          {accounts.map(item => <div key={item.connection_id} style={cardStyle} className="account-card">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <strong>{providerLabel(item.provider_id)}</strong>
              <small className="muted">{item.ownership_scope === "PERSONAL" ? "Personal" : item.ownership_scope?.toLowerCase() ?? "Personal"}</small>
            </div>
            <div className="muted">{item.display_name}</div>
            <small>{item.status === "REVOKED" ? "Revoked"
              : item.status === "CONNECTED" && item.verified_at ? "Connected"
              : ["CONNECTED", "VERIFICATION_PENDING"].includes(item.status) ? "Verification pending"
              : item.status.replaceAll("_", " ").toLowerCase()}</small>
            {owner && <div className="row">
              <button className="ghost" disabled={changing} aria-expanded={managed === item.connection_id}
                onClick={() => setManaged(managed === item.connection_id ? "" : item.connection_id)}>Manage</button>
              {item.status !== "REVOKED" && <button disabled={changing}
                onClick={() => void changeAccount(item, "revoke")}>Disconnect</button>}
              {item.status === "REVOKED" && <button disabled={changing}
                onClick={() => {
                  const provider = DIRECT_PROVIDERS.find(candidate => candidate.connector_id === item.provider_id);
                  if (provider) setSetup({ kind: "account", provider });
                }}>Reconnect</button>}
            </div>}
            {managed === item.connection_id && <div className="account-manage stack">
              <dl>
                <dt>Scope</dt><dd>{item.ownership_scope ?? "PERSONAL"}</dd>
                <dt>Health</dt><dd>{item.verified_at ? item.health_status ?? "Unknown" : "Unverified"}</dd>
                {item.revision !== undefined && <><dt>Revision</dt><dd>{item.revision}</dd></>}
                <dt>Resources</dt><dd>{item.authorized_resources?.length ? item.authorized_resources.join(", ") : "None granted"}</dd>
              </dl>
              {item.credential_ref && item.status !== "REVOKED" && <form className="row" onSubmit={event => void rotateAccount(event, item)}>
                <label>Rotate credential <input name="new_secret" type="password" autoComplete="new-password" minLength={12} required /></label>
                <button disabled={changing}>Rotate</button>
              </form>}
            </div>}
          </div>)}
          {projectConnectors.map(item => <div key={item.id} style={cardStyle} className="account-card">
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
    </section>

    <section className="card stack" aria-label="Discover connectors">
      <h2>Discover connectors</h2>
      <label>Search connectors <input value={search} onChange={event => setSearch(event.target.value)} placeholder="Search by name" /></label>
      <div className="row" role="tablist" aria-label="Connector categories">
        {categories.map(item => <button key={item} role="tab" aria-selected={category === item}
          onClick={() => setCategory(item)}>{item}</button>)}
      </div>
      <div style={{ display: "grid", gap: 8, gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))" }}>
        {visibleEntries.map(item => <div key={item.key} style={cardStyle}>
          <strong>{item.name}</strong>
          <div className="muted">{item.category} · v{item.version}</div>
          <small>{item.auth}</small>
          <div className="row">
            {owner
              ? <button onClick={() => { setSetup(item.setup); setFocusedError(""); }}>Configure</button>
              : <small>Owner access required</small>}
          </div>
        </div>)}
        {visibleEntries.length === 0 && <p className="muted">No connectors match this search.</p>}
      </div>
    </section>

    {setup && <section className="card stack" role="dialog" aria-modal="false"
      aria-label={setup.kind === "account" ? "Configure " + setup.provider.name : "Configure " + setup.connector.name}>
      <h2>{setup.kind === "account" ? setup.provider.name : setup.connector.name}</h2>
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
          <label>Authorized resource (optional, e.g. org/repo) <input name="resource" maxLength={200} /></label>
          <label>Scoped credential (optional) <input name="secret" type="password" autoComplete="new-password" /></label>
          <p className="muted">{setup.provider.auth}. Live OAuth registration is not configured for this build; use a scoped credential.</p>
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
    </section>}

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
      {model && <p className="muted">Selected model connection: {model}</p>}
      <ModelSettings base={base} owner={owner} blocked={false} load={load} save={put} onActive={setModel} />
      <SelfServiceConnections base={base} projects={projects} />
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
    <section className="card stack">
      <h2>Administration</h2>
      <p className="section-desc">Open an administration surface. Each view keeps its own evidence.</p>
      <div className="row">
        <button aria-pressed={panel === "infrastructure"} onClick={() => setPanel("infrastructure")}>Infrastructure plans</button>
        <button aria-pressed={panel === "readiness"} onClick={() => setPanel("readiness")}>Governance and audit</button>
        <button aria-pressed={panel === "ecosystem"} onClick={() => setPanel("ecosystem")}>API access and integrations</button>
      </div>
    </section>
    {panel === "infrastructure" && <CloudPanel base={base} owner={owner} repositoryId="" load={load} post={post} />}
    {panel === "readiness" && <ReadinessPanel base={base} owner={owner} load={load} save={put} />}
    {panel === "ecosystem" && <EcosystemPanel base={base} owner={owner} workspaceId={workspace.id} load={load} post={post} />}
  </div>;
}

export function AutomationsView({ base, owner }: { base: string; owner: boolean }) {
  return <OperationsPanel base={base} owner={owner} load={load} post={post} />;
}
