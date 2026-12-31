"use client";

import { MouseEvent, ReactNode, useEffect, useState } from "react";
import { View, viewAddress } from "../../lib/routes";
import { Conversation, User, Workspace } from "../../lib/workspace-api";
import { Brand } from "./sign-in";
import { useMenus } from "./use-menus";
import { WorkspaceIcon } from "./workspace-icon";

export const views = [
  { id: "chat", title: "Chat", icon: "chat" }, { id: "repositories", title: "Projects", icon: "projects" },
  { id: "integrations", title: "Connectors", icon: "connectors" }, { id: "history", title: "Search", icon: "history" },
  { id: "plans", title: "Activity", icon: "activity" }, { id: "knowledge", title: "Knowledge", icon: "knowledge" },
  { id: "operations", title: "Automations", icon: "automation" }, { id: "settings", title: "Settings", icon: "settings" },
  { id: "connectors", title: "Connectors", icon: "connectors" },
  { id: "project", title: "Status", icon: "apps" },
] satisfies readonly { id: View; title: string; icon: string }[];
/** The same places, in the same order, on every page. */
const SIDEBAR: View[] = ["history", "repositories", "project", "plans", "operations", "integrations", "knowledge"];

const viewDescriptions: Partial<Record<View, string>> = {
  repositories: "Choose a repository to work on, or add another one.",
  integrations: "Discover integrations and manage connected accounts.",
  connectors: "Discover integrations and manage connected accounts.",
  history: "Find and reopen your saved conversations.",
  knowledge: "Search the saved facts about DevOps tools, such as versions and official pages.",
  plans: "Review plans and recent workspace activity.",
  operations: "What MercurivOps does by itself, and the problems it found.",
  settings: "Manage workspace preferences and model settings.",
  project: "What is running, which tools work, and what happened.",
};

type Props = {
  user: User;
  workspaces: Workspace[];
  selected: string;
  view: View;
  missing: boolean;
  waiting: number;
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
  const current = props.missing ? null : props.view === "connectors" ? "integrations" : props.view;
  const title = props.missing ? "Page not found" : props.view === "chat" ? props.activeTitle || "New chat"
    : views.find(item => item.id === props.view)!.title;
  useEffect(() => { document.title = `${title} · MercurivOps`; }, [title]);
  useMenus(`${props.view}:${props.missing}`);
  // A plain click moves within the app; a modified or middle click is left to the browser.
  function follow(event: MouseEvent, action: () => void) {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    select(action);
  }
  const address = (view: View) => viewAddress(view, typeof window === "undefined" ? "" : window.location.search);
  function navItem(id: View) {
    const item = views.find(entry => entry.id === id)!;
    const badge = id === "plans" ? props.waiting : 0;
    const label = badge ? `${item.title}, ${badge} waiting for your approval` : item.title;
    return <a className="rail-link" key={id} href={address(id)} aria-label={label} title={label}
      aria-current={current === id ? "page" : undefined} onClick={event => follow(event, () => props.navigate(id))}>
      <WorkspaceIcon name={item.icon as Parameters<typeof WorkspaceIcon>[0]["name"]} /><span>{item.title}</span>
      {badge > 0 && <span className="rail-badge" aria-hidden="true">{badge}</span>}
    </a>;
  }
  return <div className="workspace-frame" data-collapsed={collapsed} data-view={props.view}>
    <a className="skip-link" href="#workspace-content">Skip to workspace content</a>
    <button className="mobile-navigation ghost" aria-controls="workspace-navigation" aria-expanded={navigation}
      aria-label={navigation ? "Hide navigation" : "Show navigation"} onClick={() => setNavigation(!navigation)}>
      <WorkspaceIcon name="rail" />
    </button>
    <aside className="workspace-rail" id="workspace-navigation" data-expanded={navigation}
      onKeyDown={event => { if (event.key === "Escape") setNavigation(false); }}>
      <div className="rail-header"><a className="rail-home" href={address("chat")} aria-label="MercurivOps home"
        onClick={event => follow(event, () => props.navigate("chat"))}><Brand /></a>
        <button type="button" className="rail-collapse ghost" aria-expanded={!collapsed} title={collapsed ? "Expand navigation" : "Collapse navigation"}
          aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
          aria-controls="rail-content" onClick={() => setCollapsed(!collapsed)}>
          <WorkspaceIcon name="rail" />
        </button>
      </div>
      <div className="rail-content" id="rail-content">
        {props.selected && <button className="rail-new rail-link" aria-label="New chat" title="New chat" disabled={props.busy}
          onClick={() => select(props.newConversation)}><WorkspaceIcon name="plus" /><span>New chat</span></button>}
        <nav aria-label="Workspace" className="rail-nav">{SIDEBAR.map(navItem)}</nav>
        {props.recent.length > 0 && <section aria-labelledby="recent-chats-title" className="rail-history">
          <h2 id="recent-chats-title">Recent chats</h2>
          {props.recent.map(item => <a key={item.id} title={item.title} aria-disabled={props.busy || undefined}
            href={`/?conversation=${encodeURIComponent(item.id)}`}
            aria-current={props.view === "chat" && !props.missing && props.active === item.id ? "page" : undefined}
            onClick={event => follow(event, () => { if (!props.busy) props.openConversation(item); })}>{item.title}</a>)}
        </section>}
        {props.recent.length > 0 && <a className="rail-all" href="/?view=search"
          onClick={event => follow(event, () => props.navigate("history"))}>View all</a>}
        <div className="rail-footer">
          <details className="rail-account" data-menu>
            <summary aria-label="Account" title={props.user.name}><span className="account-avatar" aria-hidden="true">{initials}</span><strong>Account</strong></summary>
            <div className="rail-account-menu">
              <small>{props.user.name}</small>
              {navItem("settings")}
              <button type="button" className="rail-link ghost" disabled={props.busy} onClick={props.signOut}>
                <WorkspaceIcon name="signout" /><span>Sign out</span></button>
            </div>
          </details>
        </div>
      </div>
    </aside>
    <main className="workspace-main" id="workspace-content" tabIndex={-1}>
      <header className="workspace-topbar">
        <div className="workspace-location">
          <details className="workspace-switcher" data-menu>
            <summary>MercurivOps</summary>
            <div className="workspace-switcher-menu stack">
              <small>Workspace</small>
              {props.workspaces.map(item => <button className="ghost" type="button" key={item.id} value={item.id}
                aria-current={item.id === props.selected || undefined} disabled={props.busy}
                onClick={() => props.changeWorkspace(item.id)}>
                {item.name}
              </button>)}
              {workspaceName && <button type="button" className="ghost" onClick={() => props.navigate("settings")}>Workspace settings</button>}
            </div>
          </details>
          {props.view === "chat" && !props.missing && props.activeTitle && <><WorkspaceIcon name="next" /><strong>{props.activeTitle}</strong></>}
        </div>
      </header>
      <div className="workspace-page">
        {props.missing ? <header className="workspace-page-heading">
          <h1 className="workspace-page-title">Page not found</h1>
          <p className="section-desc">There is no page at this address.</p>
          <p><a href="/" onClick={event => follow(event, () => props.navigate("chat"))}>Go to the home page</a></p>
        </header> : props.view === "chat" ? <h1 className="sr-only">Chat</h1> : <header className="workspace-page-heading">
          <p className="workspace-eyebrow">Workspace</p>
          <h1 className="workspace-page-title">{title}</h1>
          {viewDescriptions[props.view] && <p className="section-desc">{viewDescriptions[props.view]}</p>}
        </header>}
        {!props.missing && props.children}
      </div>
    </main>
  </div>;
}
