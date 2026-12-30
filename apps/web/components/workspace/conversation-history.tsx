"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import type { ActivityPlan } from "../../lib/activity";
import { plainText } from "../../lib/plain-text";
import { type Conversation, failureMessage, load, type Project, put, type Repository } from "../../lib/workspace-api";
import { Highlight, relativeTime } from "./chat-summary";
import { statusLabel } from "./plan-content";

type Page = { items: Conversation[]; next_cursor: string | null };

function historyPath(base: string, query: string, cursor?: string) {
  const params = new URLSearchParams({ q: query });
  if (cursor) params.set("cursor", cursor);
  return base + "/conversation-history?" + params;
}

export function ConversationHistory({ base, busy, open, projects, repositories, plans, newChat, renamed }: {
  base: string; busy: boolean; open: (item: Conversation) => void; projects: Project[]; repositories: Repository[];
  plans: ActivityPlan[]; newChat: () => void; renamed: (item: Conversation) => void;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState<Page>({ items: [], next_cursor: null });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const [editing, setEditing] = useState<{ id: string; title: string } | null>(null);
  const [renameError, setRenameError] = useState("");
  const request = useRef<AbortController | null>(null);
  const search = useRef<HTMLInputElement>(null);
  useEffect(() => { search.current?.focus(); }, []);

  async function fetchPage(term: string, cursor?: string) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      const result = await load<Page>(historyPath(base, term, cursor), controller.signal);
      if (controller.signal.aborted) return;
      setPage(previous => cursor ? {
        items: [...previous.items, ...result.items.filter(item => !previous.items.some(saved => saved.id === item.id))],
        next_cursor: result.next_cursor,
      } : result);
    } catch (failure) {
      if (!controller.signal.aborted) setError(failureMessage(failure));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  useEffect(() => {
    setPage({ items: [], next_cursor: null });
    setLoading(true);
    const delay = window.setTimeout(() => { void fetchPage(query); }, 180);
    return () => {
      window.clearTimeout(delay);
      request.current?.abort();
    };
  }, [base, query, retry]);

  async function rename(event: FormEvent) {
    event.preventDefault();
    if (!editing?.title.trim()) return;
    setRenameError("");
    try {
      const saved = await put<Conversation>(`${base}/conversations/${encodeURIComponent(editing.id)}/title`, { title: editing.title });
      setPage(previous => ({ ...previous,
        items: previous.items.map(item => item.id === saved.id ? { ...item, title: saved.title } : item) }));
      renamed(saved);
      setEditing(null);
    } catch (failure) { setRenameError(failureMessage(failure)); }
  }

  /** Where the chat works and how its latest plan stands, each only when known. */
  function facts(item: Conversation) {
    const where = projects.find(project => project.id === item.project_id)?.name
      ?? repositories.find(repo => repo.id === item.repository_id)?.name;
    const mine = plans.filter(plan => plan.conversationId === item.id);
    const state = mine.some(plan => plan.waits) ? "Needs your approval" : statusLabel(mine[0]?.status);
    return [where?.split("/").at(-1), relativeTime(item.updated_at), state].filter(Boolean).join(" · ");
  }

  const term = query.trim();
  return <section className="chat-history stack" aria-label="Saved conversations">
    <label>Search chats
      <input ref={search} type="search" placeholder="Search names, messages and projects" maxLength={100} value={query}
        onChange={event => setQuery(event.target.value)} />
    </label>
    {error && <div role="alert" className="banner error">
      {error} <button type="button" onClick={() => setRetry(value => value + 1)}>Try again</button>
    </div>}
    {!loading && !error && !page.items.length && (term
      ? <div className="stack">
        <p role="status">No chats match “{term}”.</p>
        <div className="row">
          <button type="button" className="ghost" onClick={() => { setQuery(""); search.current?.focus(); }}>Clear search</button>
          <button type="button" className="primary" disabled={busy} onClick={newChat}>New chat</button>
        </div>
      </div>
      : <p role="status">Your conversations will appear here.</p>)}
    <ul>{page.items.map(item => <li key={item.id}>
      {editing?.id === item.id
        ? <form className="row" onSubmit={rename} onKeyDown={event => { if (event.key === "Escape") setEditing(null); }}>
          <input aria-label="Chat name" autoFocus maxLength={80} required value={editing.title}
            onChange={event => setEditing({ id: item.id, title: event.target.value })} />
          <button type="submit" className="primary">Save</button>
          <button type="button" className="ghost" onClick={() => setEditing(null)}>Cancel</button>
          {renameError && <span className="error" role="alert">Not renamed. {renameError}</span>}
        </form>
        : <div className="chat-result">
          <button type="button" className="ghost chat-result-open" disabled={busy} aria-label={item.title} onClick={() => open(item)}>
            <strong><Highlight text={item.title} term={term} /></strong>
            {item.match && <span><Highlight text={plainText(item.match)} term={term} /></span>}
            <small className="muted">{facts(item)}</small>
          </button>
          <button type="button" className="ghost" aria-label={`Rename ${item.title}`}
            onClick={() => { setRenameError(""); setEditing({ id: item.id, title: item.title }); }}>Rename</button>
        </div>}
    </li>)}</ul>
    {loading && <p role="status">Loading conversations…</p>}
    {page.next_cursor && <button type="button" disabled={loading}
      onClick={() => void fetchPage(query, page.next_cursor!)}>Load more conversations</button>}
  </section>;
}
