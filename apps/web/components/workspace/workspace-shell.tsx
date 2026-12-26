"use client";

import { ReactNode, useState } from "react";
import { Conversation, User, Workspace } from "../../lib/workspace-api";
import { Brand } from "./sign-in";
import { WorkspaceIcon } from "./workspace-icon";

export const views = [
  { id: "chat", title: "Chat", icon: "chat" }, { id: "repositories", title: "Projects", icon: "projects" },
  { id: "integrations", title: "Connectors", icon: "connectors" }, { id: "history", title: "Search chats", icon: "history" },
  { id: "plans", title: "Executions", icon: "activity" }, { id: "knowledge", title: "Knowledge", icon: "knowledge" },
  { id: "operations", title: "Automations", icon: "activity" }, { id: "settings", title: "Settings", icon: "settings" },
  { id: "connectors", title: "Connectors", icon: "connectors" },
] as const;
export type View = typeof views[number]["id"];

const viewDescriptions: Partial<Record<View, string>> = {
  repositories: "Choose a repository to work on, or add another one.",
  integrations: "Discover integrations and manage connected accounts.",
  connectors: "Discover integrations and manage connected accounts.",
  history: "Find and reopen your saved conversations.",
  knowledge: "Search stored engineering knowledge and inspect its status.",
  plans: "Review plans and recent workspace activity.",
  operations: "Review workspace automation activity.",
  settings: "Manage workspace preferences and model settings.",
};

type Props = {
  user: User;
  workspaces: Workspace[];
  selected: string;
  view: View;
  recent: Conversation[];
  active: string | null;
  activeTitle: string;
  busy: boolean;
  navigate: (view: View) => void;
  changeWorkspace: (id: string) => void;
  openConversation: (item: Conversation) => void;
  newConversation: () => void;
  signOut: () => void;
  children: ReactNode;
};

export function WorkspaceShell(props: Props) {
  const [navigation, setNavigation] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const workspaceName = props.workspaces.find(item => item.id === props.selected)?.name;
  function select(action: () => void) {
    action();
    setNavigation(false);
  }
  const initials = props.user.name.trim().slice(0, 1).toUpperCase();
  function navItem(item: typeof views[number]) {
    return <button type="button" className="rail-link" key={item.id} aria-label={item.title} title={item.title}
      aria-current={props.view === item.id || (item.id === "integrations" && props.view === "connectors") ? "page" : undefined} onClick={event => {
        event.currentTarget.closest("details")?.removeAttribute("open");
        select(() => props.navigate(item.id));
      }}>
      <WorkspaceIcon name={item.icon} /><span>{item.title}</span>
    </button>;
  }
  return <div className="workspace-frame" data-collapsed={collapsed} data-view={props.view}>
    <a className="skip-link" href="#workspace-content">Skip to workspace content</a>
    <button className="mobile-navigation ghost" aria-controls="workspace-navigation" aria-expanded={navigation}
      aria-label={navigation ? "Hide navigation" : "Show navigation"} onClick={() => setNavigation(!navigation)}>
      <WorkspaceIcon name="rail" />
    </button>
    <aside className="workspace-rail" id="workspace-navigation" data-expanded={navigation}
      onKeyDown={event => { if (event.key === "Escape") setNavigation(false); }}>
      <div className="rail-header"><Brand />
        <button type="button" className="rail-collapse ghost" aria-expanded={!collapsed} title={collapsed ? "Expand navigation" : "Collapse navigation"}
          aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
          aria-controls="rail-content" onClick={() => setCollapsed(!collapsed)}>
          <WorkspaceIcon name="rail" />
        </button>
      </div>
      <div className="rail-content" id="rail-content">
        {props.selected && <button className="rail-new rail-link" aria-label="New chat" title="New chat" disabled={props.busy}
          onClick={() => select(props.newConversation)}><WorkspaceIcon name="plus" /><span>New chat</span></button>}
        <nav aria-label="Workspace" className="rail-nav">
          {props.view !== "chat" && navItem(views[0])}
          {[views[3], views[1], views[2], views[5]].map(navItem)}
        </nav>
        {props.recent.length > 0 && <section aria-labelledby="recent-chats-title" className="rail-history">
          <h2 id="recent-chats-title">Recent</h2>
          {props.recent.slice(0, 10).map(item => <button key={item.id} disabled={props.busy} title={item.title}
            style={{ lineHeight: 1.4, minHeight: "2rem", paddingBlock: "0.375rem", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis", flexShrink: 0 }}
            aria-current={props.view === "chat" && props.active === item.id ? "page" : undefined}
            onClick={() => select(() => props.openConversation(item))}>{item.title}</button>)}
        </section>}
        <div className="rail-footer">
          <details className="rail-account">
            <summary aria-label="Account" title={props.user.name}><span className="account-avatar" aria-hidden="true">{initials}</span><strong>My account</strong></summary>
            <div className="rail-account-menu">
              <small>{props.user.name}</small>
              {navItem(views[7])}
              <button className="ghost" disabled={props.busy} onClick={props.signOut}>Sign out</button>
            </div>
          </details>
        </div>
      </div>
    </aside>
    <main className="workspace-main" id="workspace-content" tabIndex={-1}>
      <header className="workspace-topbar">
        <div className="workspace-location">
          <details className="workspace-switcher">
            <summary>MercurivOps</summary>
            <div className="workspace-switcher-menu stack">
              <small>Workspace</small>
              {props.workspaces.map(item => <button className="ghost" type="button" key={item.id} value={item.id}
                aria-current={item.id === props.selected || undefined} disabled={props.busy}
                onClick={event => { event.currentTarget.closest("details")?.removeAttribute("open"); props.changeWorkspace(item.id); }}>
                {item.name}
              </button>)}
              {workspaceName && <button type="button" className="ghost" onClick={event => {
                event.currentTarget.closest("details")?.removeAttribute("open"); props.navigate("settings");
              }}>Workspace settings</button>}
            </div>
          </details>
          {props.view === "chat" && props.activeTitle && <><WorkspaceIcon name="next" /><strong>{props.activeTitle}</strong></>}
        </div>
        <details className="workspace-actions">
          <summary aria-label="Workspace tools" title="Workspace tools"><WorkspaceIcon name="more" /></summary>
          <nav aria-label="Workspace tools" className="workspace-switcher-menu">
            {[views[4], views[6]].map(navItem)}
          </nav>
        </details>
      </header>
      <div className="workspace-page">
        {props.view === "chat" ? <h1 className="sr-only">Chat</h1> : <header className="workspace-page-heading">
          <p className="workspace-eyebrow">Workspace</p>
          <h1 className="workspace-page-title">{views.find(item => item.id === props.view)?.title}</h1>
          {viewDescriptions[props.view] && <p className="section-desc">{viewDescriptions[props.view]}</p>}
        </header>}
        {props.children}
      </div>
    </main>
  </div>;
}
