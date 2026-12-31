"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import KnowledgePanel from "../../app/knowledge-panel";
import { failureMessage, generalContext, load, post, Project, Repository, User, Workspace } from "../../lib/workspace-api";
import { ChatView } from "./chat-view";
import { ConversationHistory } from "./conversation-history";
import { AwsPanel } from "./aws-panel";
import { AutomationsView } from "./automations-view";
import { AzureCloudPanel } from "./azure-cloud-panel";
import { GcpCloudPanel } from "./gcp-cloud-panel";
import { KubePanel } from "./kube-panel";
import { MagePanel } from "./mage-panel";
import { MageChatOperations } from "./mage-chat-operations";
import { HelmPanel } from "./helm-panel";
import { GitOpsPanel } from "./gitops-panel";
import { LocalDeploymentPanel } from "./local-deployment-panel";
import { LocalDeploymentOperations } from "./local-deployment-operations";
import { WorkloadRestartOperations } from "./workload-restart-operations";
import { CloudStopOperations } from "./cloud-stop-operations";
import { ProjectsView } from "./projects-view";
import { ProjectView } from "./project-view";
import { PatchOperations } from "./patch-operations";
import { CommandEvidence } from "./command-evidence";
import { ConnectorReceipts } from "./connector-receipts";
import { EngineeringExplorer } from "./engineering-explorer";
import { SignIn } from "./sign-in";
import { useConversation } from "./use-conversation";
import { WorkspaceShell } from "./workspace-shell";
import { useActivity } from "../../lib/activity";
import { readView, View, viewAddress } from "../../lib/routes";
import { ConnectionsView, ExecutionsView, SettingsView, Theme } from "./workspace-views";
import { Modal } from "./modal";

/** The apps that have a setup form below. */
const PROVIDER_SETUP: Record<string, string> = {
  aws: "AWS", azure_cloud: "Azure", gcp: "Google Cloud", kubernetes: "Kubernetes", mage: "Mage",
};

function useView() {
  const [view, setView] = useState<View>("chat");
  const [missing, setMissing] = useState(false);
  useEffect(() => {
    const sync = () => {
      const found = readView(window.location.search);
      setMissing(found === null);
      setView(found ?? "chat");
      // An old name is swapped for the current one, keeping the rest of the address.
      const address = found && viewAddress(found, window.location.search);
      if (address && address !== `/${window.location.search}`) window.history.replaceState(null, "", address + window.location.hash);
    };
    sync();
    window.addEventListener("popstate", sync);
    return () => window.removeEventListener("popstate", sync);
  }, []);

  const navigate = useCallback((next: View) => {
    if (next === view && !missing) return;
    window.history.pushState(null, "", viewAddress(next, window.location.search));
    setView(next);
    setMissing(false);
  }, [view, missing]);
  return { view, missing, navigate };
}

type AppProps = {
  user: User; workspaces: Workspace[]; workspace: Workspace;
  choose: (id: string) => void; signOut: () => void; create: (name: string) => Promise<void>;
  theme: Theme; setTheme: (theme: Theme) => void;
};

function WorkspaceExperience({ user, workspaces, workspace, choose, signOut, create, theme, setTheme }: AppProps) {
  const base = "/workspaces/" + workspace.id;
  const owner = workspace.role === "owner";
  const { view, missing, navigate } = useView();
  const changeAppTab = useCallback((tab: "discover" | "connected") =>
    navigate(tab === "discover" ? "integrations" : "connectors"), [navigate]);
  const [repositories, setRepositories] = useState<Repository[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [planRepo, setPlanRepo] = useState("");
  const [inspectedProject, setInspectedProject] = useState("");
  const [providerGuide, setProviderGuide] = useState("");
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const recordProject = (project: Project) => setProjects(items => items.some(item => item.id === project.id)
    ? items : [project, ...items]);
  const chat = useConversation(base, recordProject, user.id);
  // Read again after a page change or a finished answer, so the badge does not lag behind what was just approved.
  const activity = useActivity(base, `${view}:${chat.busy}`, repositories.flatMap(item => item.commit ? [item.commit] : []),
    chat.plans.length ? { conversationId: chat.active, runId: chat.recoveredRunId, plans: chat.plans } : undefined);
  const projectId = inspectedProject;
  useEffect(() => { setInspectedProject(chat.context.project_id || ""); }, [chat.context.project_id]);
  const projectPicker = (label: string) => <label className="standalone-field">{label}
    <select value={projectId} onChange={event => setInspectedProject(event.target.value)}>
      <option value="">Select a project</option>
      {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
    </select>
  </label>;
  const refresh = useCallback(async () => {
    const [repos, saved] = await Promise.allSettled([
      load<Repository[]>(base + "/repositories"), load<Project[]>(base + "/projects"),
    ]);
    if (repos.status === "fulfilled" && Array.isArray(repos.value)) setRepositories(repos.value);
    if (saved.status === "fulfilled" && Array.isArray(saved.value)) setProjects(saved.value);
    if (repos.status === "rejected" || saved.status === "rejected" ||
      (repos.status === "fulfilled" && !Array.isArray(repos.value)) ||
      (saved.status === "fulfilled" && !Array.isArray(saved.value))) {
      throw new Error("Some workspace lists could not be loaded. Previously loaded items have been kept.");
    }
    setError("");
  }, [base]);

  async function retryRefresh() {
    setRefreshing(true);
    try { await refresh(); } catch (failure) { setError(failureMessage(failure)); }
    finally { setRefreshing(false); }
  }

  useEffect(() => {
    let current = true;
    refresh().catch(error => { if (current) setError(failureMessage(error)); });
    return () => { current = false; };
  }, [refresh]);

  const providerPanels = <>
        {projects.length === 0 && <p>Create a project before setting up an infrastructure connection.</p>}
        {projects.length > 0 && (!providerGuide || providerGuide === "aws") && <section className="workspace-sections" aria-label="AWS connections">
          {projectPicker("Project for AWS connections")}
          {projectId && <AwsPanel key={projectId} base={base} projectId={projectId} />}
        </section>}
        {projects.length > 0 && (!providerGuide || providerGuide === "azure_cloud") && <section className="workspace-sections" aria-label="Azure Cloud">
          {projectPicker("Project for Azure connections")}
          {projectId && <AzureCloudPanel key={projectId} base={base} projectId={projectId} />}
        </section>}
        {projects.length > 0 && (!providerGuide || providerGuide === "gcp") && <section className="workspace-sections" aria-label="Google Cloud">
          {projectPicker("Project for GCP connections")}
          {projectId && <GcpCloudPanel key={projectId} base={base} projectId={projectId} />}
        </section>}
        {projects.length > 0 && (!providerGuide || providerGuide === "kubernetes") && <section className="workspace-sections" aria-label="Kubernetes">
          {projectPicker("Project for Kubernetes connections")}
          {projectId && <KubePanel key={projectId} base={base} projectId={projectId} />}
        </section>}
        {projects.length > 0 && (!providerGuide || providerGuide === "mage") && <section className="workspace-sections" aria-label="Mage">
          {projectPicker("Project for Mage connections")}
          {projectId && <MagePanel key={projectId} base={base} projectId={projectId} />}
        </section>}
  </>;

  return <WorkspaceShell user={user} workspaces={workspaces} selected={workspace.id} view={view} missing={missing} waiting={activity.waiting}
    busy={chat.busy} recent={chat.recent} active={chat.active} activeTitle={chat.title} navigate={navigate}
    changeWorkspace={choose} signOut={signOut}
    newConversation={() => { chat.reset(); navigate("chat"); }}
    openConversation={item => { chat.open(item); navigate("chat"); }}>
    {error && <div className="banner error row" role="alert"><span>{error}</span>
      <button type="button" className="ghost" disabled={refreshing} onClick={() => void retryRefresh()}>
        {refreshing ? "Retrying…" : "Retry workspace lists"}
      </button></div>}
    {view === "project" && <ProjectView base={base} projects={projects} projectId={projectId}
      choose={setInspectedProject} openConnections={() => navigate("connectors")}
      ask={text => { chat.reset({ ...generalContext, project_id: projectId }); chat.setDraft(text); navigate("chat"); }} />}
    {view === "history" && <ConversationHistory base={base} busy={chat.busy} projects={projects} repositories={repositories}
      plans={activity.plans} renamed={chat.renamed} newChat={() => { chat.reset(); navigate("chat"); }}
      open={item => { chat.open(item); navigate("chat"); }} />}
    {view === "chat" && <ChatView key={chat.navigationVersion}
      base={base} chat={chat} refresh={refresh} waiting={activity.plans.filter(plan => plan.waits)} repositories={repositories} projects={projects} openModels={() => navigate("settings")}
      openConnections={() => navigate("connectors")} openStatus={() => navigate("project")} owner={owner}
      operationPanel={chat.context.project_id
        ? <>
          {chat.active && <PatchOperations key={chat.active + String(chat.messages.length)} base={base} conversation={chat.active} />}
          {chat.active && <CommandEvidence key={chat.active} base={base} conversation={chat.active} />}
          {chat.active && <ConnectorReceipts key={chat.active + String(chat.messages.length) + "-receipts"} base={base} conversation={chat.active} />}
          {owner && chat.active && <CloudStopOperations key={chat.active + String(chat.messages.length) + "-cloud"}
            base={base} project={chat.context.project_id} conversation={chat.active} />}
          {owner && chat.active && <CloudStopOperations key={chat.active + String(chat.messages.length) + "-azure"}
            base={base} project={chat.context.project_id} conversation={chat.active} provider="azure" />}
          {owner && chat.active && <CloudStopOperations key={chat.active + String(chat.messages.length) + "-gcp"}
            base={base} project={chat.context.project_id} conversation={chat.active} provider="gcp" />}
          {owner && chat.active && <WorkloadRestartOperations key={chat.active + String(chat.messages.length) + "-kube"}
            base={base} project={chat.context.project_id} conversation={chat.active} />}
          {owner && chat.active && <LocalDeploymentOperations key={chat.active + String(chat.messages.length) + "-local"}
            base={base} project={chat.context.project_id} conversation={chat.active} />}
          {chat.active && <MageChatOperations key={chat.active + "-magechat"} base={base} projectId={chat.context.project_id}
            owner={owner} messageCount={chat.messages.length} />}
        </> : undefined}
      openExecutions={() => { setPlanRepo(chat.context.repository_id ?? ""); navigate("plans"); }} />}
    {view === "repositories" && <>
      <ProjectsView base={base} user={user} owner={owner} repositories={repositories}
        projects={projects} activeProject={projectId} selectProject={setInspectedProject} refresh={refresh}
        openApps={() => navigate("integrations")}
        openChat={id => { chat.reset({ ...generalContext, project_id: id }); navigate("chat"); }}
        openPlans={id => { setPlanRepo(id); navigate("plans"); }} />
      {projects.length > 0 && <details className="workspace-sections">
        <summary>Advanced engineering</summary>
        {projectPicker("Project for engineering")}
        {projectId && <EngineeringExplorer key={projectId} base={base} projectId={projectId}
          conversationId={chat.context.project_id === projectId ? chat.active : null} owner={owner} />}
        {owner && projectId && <HelmPanel key={projectId + "-helm"} base={base} projectId={projectId} />}
        {owner && projectId && <GitOpsPanel key={projectId + "-gitops"} base={base} projectId={projectId} />}
        {owner && projectId && <LocalDeploymentPanel key={projectId + "-local"} base={base} projectId={projectId} />}
      </details>}
    </>}
    {view === "plans" && <>
      {chat.active && chat.context.project_id && <details className="workspace-sections">
        <summary>Conversation operation receipts</summary>
        {owner && <CloudStopOperations base={base} project={chat.context.project_id} conversation={chat.active} />}
        {owner && <CloudStopOperations base={base} project={chat.context.project_id} conversation={chat.active} provider="azure" />}
        {owner && <CloudStopOperations base={base} project={chat.context.project_id} conversation={chat.active} provider="gcp" />}
        {owner && <WorkloadRestartOperations base={base} project={chat.context.project_id} conversation={chat.active} />}
        {owner && <LocalDeploymentOperations base={base} project={chat.context.project_id} conversation={chat.active} />}
        <PatchOperations key={chat.active} base={base} conversation={chat.active} />
        <CommandEvidence key={chat.active + "-commands"} base={base} conversation={chat.active} />
        <ConnectorReceipts key={chat.active + "-receipts"} base={base} conversation={chat.active} />
      </details>}
      <ExecutionsView base={base} activity={activity} repositories={repositories} owner={owner}
        projects={projects} projectId={projectId} setProjectId={setInspectedProject}
        repoId={planRepo} choose={setPlanRepo} objective={chat.messages.filter(item => item.role === "user").at(-1)?.content} />
    </>}
    {(view === "integrations" || view === "connectors") && <>
      <ConnectionsView refresh={refresh}
        openChat={id => { chat.reset({ ...generalContext, project_id: id }); navigate("chat"); }} base={base} repositories={repositories} projects={projects} owner={owner} userId={user.id}
        tab={view === "integrations" ? "discover" : "connected"}
        changeTab={changeAppTab} guide={setProviderGuide} />
      {owner && (providerGuide
        ? <Modal label="Set up connection" onClose={() => setProviderGuide("")}>
          <div className="workspace-sections">
            <h2>Set up {PROVIDER_SETUP[providerGuide] ?? "this app"}</h2>
            {PROVIDER_SETUP[providerGuide] ? providerPanels
              : <p>There is no setup form for this app here yet.</p>}
          </div>
        </Modal>
        : <details className="workspace-sections advanced-provider-setup">
          <summary>Advanced provider setup</summary>
          {providerPanels}
        </details>)}
    </>}
    {view === "knowledge" && <KnowledgePanel base={base} load={load}
      refreshEvidence={owner ? () => post(base + "/knowledge/refresh") : undefined} />}
    {view === "operations" && <AutomationsView base={base} />}
    {view === "settings" && <SettingsView base={base} workspace={workspace} theme={theme} setTheme={setTheme} createWorkspace={create} />}
  </WorkspaceShell>;
}

function FirstWorkspace({ create, signOut }: { create: (name: string) => Promise<void>; signOut: () => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = String(new FormData(event.currentTarget).get("name") ?? "").trim();
    if (!name || busy) return;
    setBusy(true);
    setError("");
    try { await create(name); } catch (error) { setError(failureMessage(error)); }
    finally { setBusy(false); }
  }
  return <main className="auth-shell"><section className="auth-card">
    <h1>Create a workspace</h1>
    <form className="stack" onSubmit={submit}>
      <label>Workspace name<input name="name" maxLength={80} required /></label>
      <button className="primary" disabled={busy}>Create workspace</button>
    </form>
    {error && <p role="alert">{error}</p>}
    <button type="button" className="ghost" onClick={signOut}>Sign out</button>
  </section></main>;
}

export function WorkspaceApp() {
  const [user, setUser] = useState<User>();
  const [loading, setLoading] = useState(true);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [selected, setSelected] = useState("");
  const [theme, setTheme] = useState<Theme>("system");
  const [error, setError] = useState("");
  const workspace = workspaces.find(item => item.id === selected);

  useEffect(() => {
    if (!user) return;
    const reauthenticate = () => {
      setUser(undefined);
      setWorkspaces([]);
      setSelected("");
      setError("Your session ended. Sign in to continue.");
    };
    window.addEventListener("mercurivops-auth-required", reauthenticate);
    return () => window.removeEventListener("mercurivops-auth-required", reauthenticate);
  }, [user]);

  const refresh = useCallback(async () => {
    const profile = await load<User>("/me");
    let items = await load<Workspace[]>("/workspaces");
    if (!items.length) {
      await post("/workspaces/personal");
      items = await load<Workspace[]>("/workspaces");
    }
    const remembered = localStorage.getItem("mercurivops-workspace");
    setUser(profile);
    setWorkspaces(items);
    setSelected(items.some(item => item.id === remembered) ? remembered! : items[0]?.id || "");
  }, []);

  useEffect(() => {
    const update = () => { void refresh().catch(error => setError(failureMessage(error))); };
    window.addEventListener("mercurivops-workspaces-changed", update);
    return () => window.removeEventListener("mercurivops-workspaces-changed", update);
  }, [refresh]);

  useEffect(() => {
    const stored = localStorage.getItem("mercurivops-theme");
    if (stored === "light" || stored === "dark") {
      document.documentElement.dataset.theme = stored;
      setTheme(stored);
    }
    refresh().catch(error => {
      if (failureMessage(error) !== "Sign in to continue.") setError(failureMessage(error));
    }).finally(() => setLoading(false));
  }, [refresh]);

  function choose(id: string) {
    const url = new URL(window.location.href);
    url.searchParams.delete("conversation");
    window.history.replaceState(null, "", url);
    localStorage.setItem("mercurivops-workspace", id);
    setSelected(id);
  }

  async function create(name: string) {
    const saved = await post<Workspace>("/workspaces", {
      name, ...(workspace ? { organization_id: workspace.organization_id } : {}),
    });
    setWorkspaces(await load<Workspace[]>("/workspaces"));
    choose(saved.id);
  }

  function signOut() {
    void post("/auth/logout").then(() => {
      choose("");
      setUser(undefined);
      setWorkspaces([]);
      setError("");
    }).catch(error => setError(failureMessage(error)));
  }

  if (loading) return <main className="auth-shell"><p role="status">Opening MercurivOps…</p></main>;
  return <>
    {error && <p className="workspace-alert banner error" role="alert">{error}</p>}
    {!user ? <SignIn onSignedIn={async () => { await refresh(); setError(""); }} />
      : !workspace ? <FirstWorkspace create={create} signOut={signOut} />
        : <WorkspaceExperience key={workspace.id} user={user} workspaces={workspaces} workspace={workspace}
          choose={choose} signOut={signOut} create={create} theme={theme} setTheme={value => {
            localStorage.setItem("mercurivops-theme", value);
            document.documentElement.dataset.theme = value;
            setTheme(value);
          }} />}
  </>;
}
