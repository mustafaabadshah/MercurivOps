"use client";

import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import MarkdownBody from "../../app/markdown";
import { AccountResource, Context, failureMessage, generalContext, load, post, Project, Repository } from "../../lib/workspace-api";
import { AccountChoice, buildChatToolGroups, ChatTools, ConnectorInstanceChoice } from "./chat-tools";
import { useConversation } from "./use-conversation";
import { WorkspaceIcon } from "./workspace-icon";
import { ApprovalReview } from "./approval-review";
import { ModelReadiness, ModelSetup } from "./model-setup";

function progressText(activity: ReturnType<typeof useConversation>["activity"], hasSourceContext: boolean) {
  const latest = activity.at(-1);
  if (latest?.kind === "status" && latest.text === "Investigating repository" && !hasSourceContext) {
    return "Reviewing your request…";
  }
  if (latest?.kind === "status" || latest?.kind === "interrupt") return latest.text;
  if (latest?.kind === "plan") return "Preparing a proposal for your review…";
  if (latest?.kind === "tool") return "Checking available tools and evidence…";
  return "Working on your request…";
}

export function ContextPicker({ value, choose, repositories, projects, accountResources = [], disabled, label = "Chat context" }: {
  value: Context; choose: (context: Context) => void; repositories: Repository[]; projects: Project[];
  accountResources?: AccountResource[]; disabled?: boolean; label?: string;
}) {
  return <label className="context-picker"><span className="sr-only">{label}</span>
    <select disabled={disabled} value={value.account_resource_id ? "acct:" + value.account_resource_id
      : value.repository_id ? "repo:" + value.repository_id
      : value.project_id ? "project:" + value.project_id : ""} onChange={event => {
        const key = event.target.value;
        choose(key.startsWith("acct:") ? { ...generalContext, account_resource_id: key.slice(5) }
          : key.startsWith("repo:") ? { ...generalContext, repository_id: key.slice(5) }
          : key.startsWith("project:") ? { ...generalContext, project_id: key.slice(8) } : generalContext);
      }}>
      <option value="">General workspace</option>
      {accountResources.length > 0 && <optgroup label="Connected repositories">
        {accountResources.map(item => (
          <option key={item.context_key} value={"acct:" + item.context_key}>
            {item.repository_name} ({item.account})
          </option>
        ))}
      </optgroup>}
      {projects.length > 0 && <optgroup label="Projects">
        {projects.map(project => <option key={project.id} value={"project:" + project.id}>{project.name}</option>)}
      </optgroup>}
      {repositories.length > 0 && <optgroup label="Repositories">
        {repositories.map(repo => <option key={repo.id} value={"repo:" + repo.id}>{repo.name}</option>)}
      </optgroup>}
    </select>
  </label>;
}

export function ChatView({ base, chat, repositories, projects, openExecutions, openModels, openConnections, operationPanel }: {
  base: string;
  chat: ReturnType<typeof useConversation>; repositories: Repository[]; projects: Project[];
  openExecutions: () => void; openModels: () => void; openConnections: () => void;
  operationPanel?: ReactNode;
}) {
  const question = chat.draft;
  const setQuestion = chat.setDraft;
  const [readiness, setReadiness] = useState<ModelReadiness>();
  const [setup, setSetup] = useState(false);
  const [readinessError, setReadinessError] = useState("");
  async function refreshReadiness() {
    setReadinessError("");
    try { setReadiness(await load<ModelReadiness>(base + "/model/readiness?task_type=" + (task === "auto" ? "chat" : task))); }
    catch (error) { setReadiness(undefined); setReadinessError(failureMessage(error)); }
  }
  const composer = useRef<HTMLTextAreaElement>(null);
  const contextMenu = useRef<HTMLDetailsElement>(null);
  const sourceDetails = useRef<HTMLDetailsElement>(null);
  const [mode, setMode] = useState("auto");
  const [task, setTask] = useState("auto");
  useEffect(() => { void refreshReadiness(); }, [base, task]);
  const [accounts, setAccounts] = useState<AccountChoice[]>([]);
  const [instances, setInstances] = useState<ConnectorInstanceChoice[]>([]);
  const [accountResources, setAccountResources] = useState<AccountResource[]>([]);
  const [inventoryLoaded, setInventoryLoaded] = useState(false);
  const [newProjectName, setNewProjectName] = useState("");
  const [associating, setAssociating] = useState(false);
  const [grantRepoInput, setGrantRepoInput] = useState("");
  const projectId = chat.context.project_id;
  const repositoryId = chat.context.repository_id;
  const accountResourceId = chat.context.account_resource_id ?? null;

  useEffect(() => {
    let current = true;
    setInventoryLoaded(false);
    Promise.all([
      load<{ connections: AccountChoice[] }>(base + "/connections/v31"),
      load<ConnectorInstanceChoice[]>(base + "/connectors/instances?include_all=true"),
      load<{ resources: AccountResource[] }>(base + "/account-resources").catch(() => ({ resources: [] })),
    ]).then(([accountResult, instanceResult, resourceResult]) => {
      if (!current) return;
      setAccounts(accountResult.connections ?? []);
      setInstances(instanceResult ?? []);
      setAccountResources(resourceResult.resources ?? []);
      setInventoryLoaded(true);
    }).catch(() => {
      if (!current) return;
      setAccounts([]);
      setInstances([]);
      setAccountResources([]);
      setInventoryLoaded(true);
    });
    return () => { current = false; };
  }, [base, projectId, repositoryId, accountResourceId]);

  const projectAccounts = accounts.filter(item => item.project_id === projectId && item.status === "CONNECTED");
  const awsChoices = projectAccounts.filter(item => item.provider_id === "aws" && item.aws_role);
  const azureChoices = projectAccounts.filter(item => item.provider_id === "azure_cloud" && item.azure_identity);
  const gcpChoices = projectAccounts.filter(item => item.provider_id === "gcp" && item.gcp_identity);
  const kubeChoices = projectAccounts.filter(item => item.provider_id === "kubernetes" && item.kube_identity);
  const groups = buildChatToolGroups(accounts, instances, projectId ?? "", repositoryId ?? undefined);

  useEffect(() => {
    if (!inventoryLoaded || !chat.ready) return;
    const offered = buildChatToolGroups(accounts, instances, projectId ?? "", repositoryId ?? undefined);
    const toolKeys = Array.from(new Set(offered.flatMap(group => group.choices.map(choice => choice.tool_key))));
    const connectionIds = accounts.filter(item =>
      item.status === "CONNECTED" && item.project_id === projectId).map(item => item.connection_id);
    chat.reconcileInventory(toolKeys, connectionIds);
  }, [accounts, instances, inventoryLoaded, projectId, repositoryId, chat.ready]);

  const repo = repositories.find(item => item.id === chat.context.repository_id);
  const stale = Boolean(repo && (repo.needs_index || !repo.commit));

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    try {
      const current = await post<ModelReadiness>(base + "/model/readiness", {
        question: question.trim(), task_type: task, mode,
        agent: Boolean(projectId || repositoryId || accountResourceId || ["plan", "execute", "autopilot"].includes(mode)),
      });
      setReadiness(current);
      if (!current.ready_to_attempt) { setSetup(true); return; }
    } catch (error) { setReadinessError(failureMessage(error)); return; }
    if (!stale && await chat.send(question.trim(), mode, task)) setQuestion("");
  }

  const empty = !chat.messages.length && !chat.answer && !chat.busy;
  const canSuggest = !chat.busy && !chat.error && chat.messages.at(-1)?.role === "assistant";
  function suggest(prompt: string) {
    setQuestion(current => current.trim() ? current : prompt);
    composer.current?.focus();
  }
  return <section className="conversation" data-empty={empty} aria-label="Conversation">
    {setup && <ModelSetup base={base} reason={readiness && !readiness.ready_to_attempt ? readiness.reason : undefined}
      close={() => { setSetup(false); composer.current?.focus(); }}
      configured={refreshReadiness} advanced={() => { setSetup(false); openModels(); }} />}
    {empty && <h2 className="chat-empty">What can I help with?</h2>}
    <div className="messages" role="log" aria-live="polite">
      {chat.hasEarlier && <button type="button" className="ghost" onClick={() => void chat.loadEarlier()}
        disabled={chat.busy || chat.loadingEarlier}>{chat.loadingEarlier ? "Loading earlier messages…" : "Load earlier messages"}</button>}
      {chat.messages.map((message, index) => <article className={`chat-message ${message.role}`} key={index}>
        <strong>{message.role === "user" ? "You" : "MercurivOps"}</strong>
        <MarkdownBody content={message.content} />
      </article>)}
      {chat.pendingQuestion && <article className="chat-message user" aria-label="Message being sent">
        <strong>You</strong><MarkdownBody content={chat.pendingQuestion} />
      </article>}
      {chat.busy && <div className="chat-progress" role="status">
        <span className="chat-progress-indicator" aria-hidden="true" />{progressText(chat.activity, Boolean(projectId || repositoryId))}
      </div>}
      {chat.answer && <article className="chat-message assistant">
        <strong>MercurivOps</strong><MarkdownBody content={chat.answer} />
      </article>}
    </div>
    {chat.activity.length > 0 && <details className="conversation-evidence">
      <summary>Activity · {chat.activity.length} {chat.activity.length === 1 ? "event" : "events"}</summary>
      <ul>{chat.activity.map((item, index) => <li key={index}>{item.text}</li>)}</ul>
      {chat.activity.some(item => item.kind === "plan" || item.kind === "interrupt") &&
        <button onClick={openExecutions}>Open executions</button>}
    </details>}
    {chat.evidence.length > 0 && <details className="conversation-evidence" ref={sourceDetails}>
      <summary>Repository evidence · {chat.evidence.length} files</summary>
      <ul>{chat.evidence.map(item => <li key={item.path}>
        {item.url?.startsWith("https://github.com/") ? <a href={item.url} target="_blank" rel="noreferrer">
          <code>{item.path}</code></a> : <code>{item.path}</code>}
        {item.commit && <small> · {item.commit.slice(0, 8)}</small>}
      </li>)}</ul>
    </details>}
    {chat.error && <p className="banner error" role="alert">{chat.error}</p>}
    {chat.managedInterrupt && <section className="card stack" role="region" aria-label="In-chat authorization required" data-attempt-id={chat.managedInterrupt.payload.attempt_id || ""}>
      <strong>Connect {chat.managedInterrupt.payload.provider_id}</strong>
      <p className="muted">{chat.managedInterrupt.payload.message}</p>
      {chat.managedAuthStatus?.status === "connected" && !chat.managedAuthStatus.grant_ready && chat.managedAuthStatus.connection_id && (
        <div className="row">
          <input
            aria-label="Grant repository"
            placeholder="owner/repo"
            value={grantRepoInput}
            onChange={event => setGrantRepoInput(event.target.value)}
          />
          <button
            type="button"
            className="primary"
            disabled={chat.busy || !/^[^/\s]+\/[^/\s]+$/.test(grantRepoInput.trim())}
            onClick={() => void chat.grantManagedRepo(grantRepoInput)}
          >
            Grant repository
          </button>
        </div>
      )}
      <div className="row">
        {chat.managedInterrupt.payload.authorize_url && (
          <a className="primary" href={chat.managedInterrupt.payload.authorize_url} target="_blank" rel="noreferrer">
            Authorize {chat.managedInterrupt.payload.provider_id}
          </a>
        )}
        <button type="button" className="ghost" onClick={openConnections}>Open Connectors</button>
        <button type="button" disabled={chat.busy} onClick={() => void chat.resumeManaged()}>
          Continue investigation
        </button>
        <button type="button" className="ghost" disabled={chat.busy} onClick={() => void chat.resumeManaged(undefined, undefined, true)}>
          Cancel
        </button>
      </div>
    </section>}
    <ApprovalReview>{operationPanel}</ApprovalReview>
    {canSuggest && <details className="chat-suggestions">
      <summary>Suggested next steps</summary>
      <div className="row">
        <button type="button" onClick={event => {
          event.currentTarget.closest("details")?.removeAttribute("open");
          suggest("What should I do next based on your last response?");
        }}>Ask for next steps</button>
        {chat.evidence.length > 0 && <button type="button" onClick={() => {
          if (!sourceDetails.current) return;
          sourceDetails.current.open = true;
          sourceDetails.current.querySelector("summary")?.focus();
        }}>Review sources</button>}
      </div>
    </details>}
    {stale && <p role="status">Refresh this repository’s index in Projects before sending.</p>}
    <form className="conversation-composer" onSubmit={submit}>
      <label className="sr-only" htmlFor="workspace-question">Message</label>
      <textarea ref={composer} id="workspace-question" rows={2} maxLength={3000} required placeholder="Ask anything"
        value={question} onChange={event => setQuestion(event.target.value)}
        onKeyDown={event => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            event.currentTarget.form?.requestSubmit();
          }
        }} />
      <button type="button" className="ghost composer-readiness" onClick={() => setSetup(true)}>
        {readiness?.state === "LOCAL_EVIDENCE" ? "Local evidence · no model reasoning"
          : readiness?.ready_to_attempt ? `${readiness.effective_provider} · configured locally`
            : readinessError ? "Model status unavailable · retry setup" : readiness ? "Connect a model to start" : "Checking model readiness…"}
      </button>
      <div className="composer-actions">
        <details className="conversation-options context-menu" ref={contextMenu}>
          <summary title="Project context" aria-label="Project context"><WorkspaceIcon name="plus" /></summary>
          <div className="conversation-options-panel stack">
            <strong>Chat context</strong>
            <ContextPicker value={chat.context} choose={context => { void chat.updateContext(context); if (contextMenu.current) contextMenu.current.open = false; }}
              repositories={repositories} projects={projects} accountResources={accountResources} disabled={chat.busy} />
            {accountResourceId && (() => {
              const selectedRes = accountResources.find(item => item.context_key === accountResourceId);
              if (!selectedRes) return null;
              return <div className="stack">
                <input type="text" placeholder="Optional new project name" value={newProjectName}
                  disabled={associating} onChange={e => setNewProjectName(e.target.value)} />
                <button type="button" className="ghost" disabled={associating || !newProjectName.trim()} onClick={async () => {
                  setAssociating(true);
                  try {
                    const created = await post<Project>(base + "/projects", { name: newProjectName.trim() });
                    await post(`${base}/projects/${encodeURIComponent(created.id)}/sources/account-repository`, {
                      connection_id: selectedRes.connection_id,
                      resource_id: selectedRes.resource_id,
                      label: selectedRes.repository_name,
                    });
                    setNewProjectName("");
                    await chat.updateContext({ ...generalContext, project_id: created.id });
                    if (contextMenu.current) contextMenu.current.open = false;
                  } catch (err) { setReadinessError(failureMessage(err)); }
                  finally { setAssociating(false); }
                }}>Save to new project</button>
              </div>;
            })()}
          </div>
        </details>
        <ChatTools projectId={projectId ?? ""} openConnections={openConnections}
          excluded={chat.excluded} setConnectionEnabled={chat.setConnectionEnabled} groups={groups} />
        <span className="composer-status" aria-hidden="true" />
      <details className="conversation-options">
        <summary aria-label="Response options">{{ auto: "Auto", ask: "Ask", plan: "Plan", execute: "Execute", autopilot: "Autopilot" }[mode]}</summary>
        <div className="conversation-options-panel stack">
      {[
        { label: "AWS connection", choices: awsChoices, selected: chat.awsConnection, choose: chat.chooseAwsConnection },
        { label: "Azure connection", choices: azureChoices, selected: chat.azureConnection, choose: chat.chooseAzureConnection },
        { label: "GCP connection", choices: gcpChoices, selected: chat.gcpConnection, choose: chat.chooseGcpConnection },
        { label: "Kubernetes connection", choices: kubeChoices, selected: chat.kubeConnection, choose: chat.chooseKubeConnection },
      ].map(({ label, choices, selected, choose }) => (choices.length > 0 || selected) && <label key={label}>{label}
        <select value={selected} disabled={chat.busy} onChange={event => choose(event.target.value)}>
          <option value="">{choices.length > 1 ? "Choose a connection" : "No explicit selection"}</option>
          {selected && !choices.some(item => item.connection_id === selected) &&
            <option value={selected}>Selected connection unavailable</option>}
          {choices.map(item => <option key={item.connection_id} value={item.connection_id}>
            {item.display_name} · {item.kube_identity ? item.kube_identity.cluster_id + "/" + item.kube_identity.namespace :
              item.gcp_identity?.project_id ?? item.azure_identity?.subscription_id ?? item.aws_role?.account_id}
            {item.aws_role ? " · " + item.aws_role.region : ""}
          </option>)}
        </select>
      </label>)}
          <label>Mode<select value={mode} onChange={event => setMode(event.target.value)}>
            <option value="auto">Auto</option><option value="ask">Ask</option><option value="plan">Plan</option>
            <option value="execute">Execute</option><option value="autopilot">Autopilot</option>
          </select></label>
          <label>Task<select value={task} onChange={event => setTask(event.target.value)}>
            <option value="auto">Auto</option><option value="chat">Q&amp;A</option><option value="planning">Architecture</option>
            <option value="coding">Engineering</option><option value="review">Review</option>
          </select></label>
          <button className="ghost" type="button" onClick={() => setSetup(true)}>Model settings</button>
          {chat.model && <small>{chat.model}</small>}
          {!chat.active && <button className="ghost" type="button" disabled={chat.busy} onClick={chat.showEarlier}>Earlier messages</button>}
        </div>
      </details>
        {chat.activeRun ? <button type="button" className="primary" onClick={() => void chat.stop()} disabled={chat.cancelRequested}
          aria-label={chat.cancelRequested ? "Cancellation requested" : "Stop run"}>
          {chat.cancelRequested ? "Stopping…" : "Stop"}
        </button> : <button className="primary composer-send" aria-label={chat.busy ? "Sending" : "Send"} title="Send message"
          disabled={!chat.ready || chat.busy || stale || !question.trim()}>
          <WorkspaceIcon name="arrow" />
        </button>}
      </div>
    </form>
    {readiness && !readiness.ready_to_attempt && <p className="chat-hint" role="status">{readiness.reason} Your question will be preserved.</p>}
    {readinessError && <p role="alert">{readinessError}</p>}
    {empty && <p className="chat-hint">Start a conversation or bring an existing project</p>}
  </section>;
}
