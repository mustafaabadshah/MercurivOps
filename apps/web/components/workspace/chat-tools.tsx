"use client";

import { useEffect, useId, useRef, useState } from "react";
import { closeMenus, MENU_OPENED } from "./use-menus";

export type AccountChoice = {
  connection_id: string;
  provider_id: string;
  display_name: string;
  project_id?: string | null;
  ownership_scope?: string;
  auth_strategy?: string;
  verified_at?: string | null;
  status: string;
  authorized_resources?: string[];
  aws_role?: { account_id: string; region: string };
  azure_identity?: { subscription_id: string };
  gcp_identity?: { project_id: string };
  kube_identity?: { cluster_id: string; namespace: string };
};

export type ConnectorInstanceChoice = {
  id: string;
  connector_id: string;
  connector_version?: string;
  target_kind: "workspace" | "repository" | "device" | "project";
  target_id: string;
  label: string;
  status: "active" | "revoked" | "reconnect_required";
  availability?: string;
};

export type ToolChoice = {
  tool_key: string;
  display_name: string;
  provider_id: string;
  detail?: string;
};

export type ToolGroup = {
  key: string;
  label: string;
  choices: ToolChoice[];
};

const providerLabels: Record<string, string> = {
  aws: "AWS",
  azure_cloud: "Azure",
  gcp: "Google Cloud",
  kubernetes: "Kubernetes",
  mage: "Mage",
  github: "GitHub",
  gitlab: "GitLab",
  jenkins: "Jenkins",
  azure_devops: "Azure DevOps",
  container_registry: "Container registry",
  ssh: "SSH server",
  local_agent: "Local agent",
  mcp: "Custom MCP",
};

const cloudProviders = ["aws", "azure_cloud", "gcp", "kubernetes"];

export function providerLabel(providerId: string): string {
  return providerLabels[providerId] ?? providerId.replaceAll("_", " ");
}

function dedupe(choices: ToolChoice[]): ToolChoice[] {
  const seen = new Set<string>();
  return choices.filter(choice => {
    if (seen.has(choice.tool_key)) return false;
    seen.add(choice.tool_key);
    return true;
  });
}

export function stableInstanceKey(instance: ConnectorInstanceChoice): string {
  if (instance.target_kind === "project") return instance.connector_id;
  if (instance.connector_id === "knowledge") return "knowledge";
  if (instance.connector_id === "github") return `github:${instance.target_id}`;
  if (instance.target_kind === "device") return `device:${instance.target_id || instance.id}`;
  return instance.connector_id;
}

/** Normalize self-service accounts and connector instances into stable tool groups. */
export function buildChatToolGroups(
  accounts: AccountChoice[], instances: ConnectorInstanceChoice[], projectId: string, repositoryId?: string,
): ToolGroup[] {
  const groups: ToolGroup[] = [];
  const relevant = accounts.filter(item => projectId && item.status === "CONNECTED" && item.project_id === projectId);
  const gitlabAccount = accounts.find(item => item.provider_id === "gitlab" && item.auth_strategy === "oauth2_pkce"
    && item.status === "CONNECTED" && item.verified_at);
  if (gitlabAccount) groups.push({ key: "gitlab-account", label: "GitLab", choices: [{
    tool_key: "gitlab-account", display_name: `${gitlabAccount.display_name} · Project list`, provider_id: "gitlab",
  }] });
  if (accounts.some(item => item.provider_id === "github" && item.auth_strategy === "oauth2_pkce"
    && item.status === "CONNECTED" && item.verified_at)) {
    groups.push({ key: "github-account", label: "GitHub", choices: [{
      tool_key: "github-account", display_name: "GitHub repository tools", provider_id: "github",
      detail: "Uses selected read grants",
    }] });
  }
  for (const provider of cloudProviders) {
    const choices = relevant.filter(item => item.provider_id === provider).map(item => ({
      tool_key: item.connection_id, display_name: item.display_name, provider_id: provider, detail: item.status,
    }));
    if (choices.length) groups.push({ key: provider, label: providerLabel(provider), choices });
  }
  const otherProviders = new Map<string, ToolChoice[]>();
  for (const item of relevant.filter(entry => !cloudProviders.includes(entry.provider_id))) {
    const choices = otherProviders.get(item.provider_id) ?? [];
    choices.push({
      tool_key: item.connection_id, display_name: item.display_name, provider_id: item.provider_id, detail: item.status,
    });
    otherProviders.set(item.provider_id, choices);
  }
  for (const [provider, choices] of otherProviders) {
    groups.push({ key: `provider:${provider}`, label: providerLabel(provider), choices });
  }
  const active = instances.filter(instance => instance.status === "active");
  const projectConnectors = dedupe(active.filter(instance =>
    instance.target_kind === "project" && instance.target_id === projectId && !["knowledge", "github"].includes(instance.connector_id)).map(instance => ({
    tool_key: instance.connector_id, display_name: instance.label, provider_id: instance.connector_id,
    detail: "Project connector",
  })));
  if (projectConnectors.length) {
    groups.push({ key: "project-connectors", label: "Project connectors", choices: projectConnectors });
  }
  const knowledge = dedupe(active.filter(instance => instance.connector_id === "knowledge").map(instance => ({
    tool_key: "knowledge", display_name: instance.label, provider_id: "knowledge", detail: instance.status,
  })));
  if (knowledge.length) groups.push({ key: "knowledge", label: "Knowledge", choices: knowledge });
  const github = dedupe(active.filter(instance => instance.connector_id === "github" && instance.target_id === repositoryId).map(instance => ({
    tool_key: `github:${instance.target_id}`, display_name: `GitHub · ${instance.label}`,
    provider_id: "github", detail: instance.status,
  })));
  if (github.length) groups.push({ key: "github", label: "GitHub inventory", choices: github });
  const devices = dedupe(active.filter(instance => projectId && instance.target_kind === "device").map(instance => ({
    tool_key: `device:${instance.target_id || instance.id}`, display_name: instance.label,
    provider_id: "local_agent", detail: instance.status,
  })));
  if (devices.length) groups.push({ key: "local-agent", label: "Local agent", choices: devices });
  return groups;
}

export function ChatTools({
  projectId,
  groups,
  excluded,
  setConnectionEnabled,
  openConnections,
}: {
  projectId: string;
  groups: ToolGroup[];
  excluded: string[];
  setConnectionEnabled: (id: string, enabled: boolean) => void;
  openConnections: () => void;
}) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const dismiss = (event: MouseEvent) => {
      if (container.current && !container.current.contains(event.target as Node)) setOpen(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      container.current?.querySelector<HTMLButtonElement>(":scope > button")?.focus();
    };
    const another = () => setOpen(false);
    document.addEventListener("mousedown", dismiss);
    document.addEventListener("keydown", escape);
    window.addEventListener(MENU_OPENED, another);
    return () => {
      window.removeEventListener(MENU_OPENED, another);
      document.removeEventListener("mousedown", dismiss);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  const activeGroups = groups.filter(group => group.choices.length > 0);
  const enabledCount = activeGroups.reduce((total, group) =>
    total + group.choices.filter(item => !excluded.includes(item.tool_key)).length, 0);

  return <div className="chat-tools" ref={container}>
    <button type="button" className="ghost" aria-expanded={open} aria-controls={panelId}
      title="Connected tools"
      onClick={() => { if (!open) closeMenus(); setOpen(value => !value); }}>
      Tools{enabledCount > 0 ? <span className="pill"> {enabledCount}</span> : null}
    </button>
    {open && <div className="chat-tools-panel" id={panelId} role="region" aria-label="Connected tools">
      <div className="chat-tools-head">
        <strong>Connected tools</strong>
        <button type="button" className="ghost" onClick={openConnections}>Manage connections</button>
      </div>
      {!projectId && activeGroups.length === 0 && <p className="muted">Connect an account or choose a project to bring more tools into Chat.</p>}
      {projectId && activeGroups.length === 0 && <p className="muted">No tools connected for this project.
        Automatic discovery still applies to authorized project connectors.</p>}
      {activeGroups.map(group => <fieldset key={group.key} className="chat-tools-group">
        <legend>{group.label}</legend>
        {group.choices.map(choice => {
          const excludedNow = excluded.includes(choice.tool_key);
          return <label className="chat-tools-choice" key={choice.tool_key}>
            <input type="checkbox" checked={!excludedNow}
              onChange={event => setConnectionEnabled(choice.tool_key, event.target.checked)} />
            <span>{choice.display_name}</span>
            <small className="muted">{excludedNow ? "Excluded for this conversation" : "Included in this conversation"}</small>
          </label>;
        })}
      </fieldset>)}
      <p className="muted chat-tools-note">Selection never expands access. The backend verifies every account,
        project, and resource grant before a tool runs.</p>
    </div>}
  </div>;
}
