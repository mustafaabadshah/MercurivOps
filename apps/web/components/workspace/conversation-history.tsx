"use client";

import { useEffect, useRef, useState } from "react";
import { type Conversation, failureMessage, load } from "../../lib/workspace-api";

type Page = { items: Conversation[]; next_cursor: string | null };

function historyPath(base: string, query: string, cursor?: string) {
  const params = new URLSearchParams({ q: query });
  if (cursor) params.set("cursor", cursor);
  return base + "/conversation-history?" + params;
}

export function ConversationHistory({ base, busy, open }: {
  base: string; busy: boolean; open: (item: Conversation) => void;
}) {
  const [query, setQuery] = useState("");
  const [page, setPage] = useState<Page>({ items: [], next_cursor: null });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const request = useRef<AbortController | null>(null);

  async function fetchPage(search: string, cursor?: string) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      const result = await load<Page>(historyPath(base, search, cursor), controller.signal);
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

  const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "long" });
  const earlier = new Date();
  const today = dateFormat.format(earlier);
  earlier.setDate(earlier.getDate() - 1);
  const yesterday = dateFormat.format(earlier);
  const groups = new Map<string, Conversation[]>();
  for (const item of page.items) {
    const date = dateFormat.format(new Date(item.updated_at * 1000));
    const heading = date === today ? "Today" : date === yesterday ? "Yesterday" : date;
    const group = groups.get(heading) ?? [];
    group.push(item);
    groups.set(heading, group);
  }

  return <section className="chat-history stack" aria-label="Saved conversations">
    <label>Search by title
      <input type="search" placeholder="Search conversations" maxLength={100} value={query}
        onChange={event => setQuery(event.target.value)} />
    </label>
    {error && <div role="alert" className="banner error">
      {error} <button type="button" onClick={() => setRetry(value => value + 1)}>Try again</button>
    </div>}
    {!loading && !error && !page.items.length &&
      <p role="status">{query.trim() ? "No matching conversations." : "Your conversations will appear here."}</p>}
    {[...groups].map(([heading, items]) => <section key={heading}>
      <h2>{heading}</h2>
      <ul>{items.map(item => <li key={item.id}>
        <button type="button" className="ghost" disabled={busy} onClick={() => open(item)}>{item.title}</button>
      </li>)}</ul>
    </section>)}
    {loading && <p role="status">Loading conversations…</p>}
    {page.next_cursor && <button type="button" disabled={loading}
      onClick={() => void fetchPage(query, page.next_cursor!)}>Load more conversations</button>}
  </section>;
}
