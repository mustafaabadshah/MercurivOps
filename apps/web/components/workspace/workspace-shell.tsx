"use client";

import { ReactNode, useState } from "react";
import { Conversation, User, Workspace } from "../../lib/workspace-api";
import { Brand } from "./sign-in";

export const views = [
  { id: "chat", title: "Chat" }, { id: "repositories", title: "Projects" },
  { id: "plans", title: "Executions" }, { id: "integrations", title: "Connections" },
  { id: "knowledge", title: "Knowledge" }, { id: "operations", title: "Automations" },
  { id: "settings", title: "Settings" }, { id: "history", title: "Chat history" },
] as const;
export type View = typeof views[number]["id"];

type Props = {
  user: User;
  workspaces: Workspace[];
  selected: string;
  view: View;
  recent: Conversation[];
  active: string | null;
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
  return <div className="workspace-frame" data-collapsed={collapsed}>
    <a className="skip-link" href="#workspace-content">Skip to workspace content</a>
    <button className="mobile-navigation ghost" aria-controls="workspace-navigation" aria-expanded={navigation}
      onClick={() => setNavigation(!navigation)}>{navigation ? "Hide navigation" : "Show navigation"}</button>
    <aside className="workspace-rail" id="workspace-navigation" data-expanded={navigation}
      onKeyDown={event => { if (event.key === "Escape") setNavigation(false); }}>
      <div className="rail-header"><Brand />
        <button type="button" className="rail-collapse ghost" aria-expanded={!collapsed}
          aria-controls="rail-content" onClick={() => setCollapsed(!collapsed)}>
          {collapsed ? "Expand navigation" : "Collapse navigation"}
        </button>
      </div>
      <div className="rail-content" id="rail-content">
        {props.workspaces.length > 0 && <label className="rail-select">Workspace
          <select value={props.selected} disabled={props.busy}
            onChange={event => select(() => props.changeWorkspace(event.target.value))}>
            {props.workspaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>}
        {props.selected && <button className="rail-new" disabled={props.busy}
          onClick={() => select(props.newConversation)}>New chat</button>}
        <nav aria-label="Workspace" className="rail-nav">
          <div className="rail-group">
            <span className="rail-group-label">Work</span>
            {views.slice(0, 3).map(item => <button aria-current={props.view === item.id ? "page" : undefined}
              onClick={() => select(() => props.navigate(item.id))} key={item.id}>{item.title}</button>)}
          </div>
          <div className="rail-group">
            <span className="rail-group-label">Configure</span>
            {views.slice(3, -1).map(item => <button aria-current={props.view === item.id ? "page" : undefined}
              onClick={() => select(() => props.navigate(item.id))} key={item.id}>{item.title}</button>)}
          </div>
        </nav>
        <button type="button" className="ghost rail-history-link"
          aria-current={props.view === "history" ? "page" : undefined}
          onClick={() => select(() => props.navigate("history"))}>Chat history</button>
        {props.recent.length > 0 && <section aria-labelledby="recent-chats-title" className="rail-history">
          <h2 id="recent-chats-title">Recent chats</h2>
          {props.recent.map(item => <button key={item.id} disabled={props.busy}
            aria-current={props.view === "chat" && props.active === item.id ? "page" : undefined}
            onClick={() => select(() => props.openConversation(item))}>{item.title}</button>)}
        </section>}
        <div className="rail-account">
          <strong>{props.user.name}</strong>
          <button className="ghost" disabled={props.busy} onClick={props.signOut}>Sign out</button>
        </div>
      </div>
    </aside>
    <main className="workspace-main" id="workspace-content" tabIndex={-1}>
      <header className="workspace-heading">
        <h1>{views.find(item => item.id === props.view)?.title}</h1>
        {workspaceName && <p className="workspace-eyebrow">{workspaceName}</p>}
      </header>
      {props.children}
    </main>
  </div>;
}
