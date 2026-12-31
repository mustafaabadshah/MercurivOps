"use client";

import { FormEvent, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Key = { id: string; name: string; prefix: string; scopes: string[]; revoked: boolean; expires_at: number | null };

const RIGHTS = [
  ["projects", "See projects, what runs, and the changes"],
  ["chat", "Ask questions about a project, which includes its code"],
  ["change", "Ask for a change. It waits here until you approve it"],
  ["read", "See the overview of the workspace (older command line)"],
  ["evals", "Run the evaluation (older command line)"],
] as const;
const word = (scope: string) => RIGHTS.find(([id]) => id === scope)?.[1] ?? scope;

/** Keys that let another app use MercurivOps. A key is shown once and never approves, merges, runs or deletes anything. */
export function ApiKeys({ base }: { base: string }) {
  const url = `${base}/tokens`;
  const [keys, setKeys] = useState<Key[] | null>(null);
  const [name, setName] = useState("");
  const [rights, setRights] = useState<string[]>(["projects", "chat"]);
  const [days, setDays] = useState(30);
  const [made, setMade] = useState("");
  const [copied, setCopied] = useState(false);
  const [removing, setRemoving] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [now, setNow] = useState(0);
  useEffect(() => {
    load<Key[]>(url).then(found => { setKeys(found); setNow(Date.now() / 1000); }).catch(failure => setError(failureMessage(failure)));
  }, [url]);

  async function act(action: () => Promise<void>) {
    setWorking(true); setError("");
    try { await action(); setKeys(await load<Key[]>(url)); setNow(Date.now() / 1000); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  const make = (event: FormEvent) => {
    event.preventDefault();
    void act(async () => {
      // A minute less than the longest time, so a clock that differs a little does not refuse it.
      const answer = await post<{ token: string }>(url, { name: name.trim(), scopes: rights, expires_at: Math.floor(Date.now() / 1000) + days * 86400 - 60 });
      setMade(answer.token); setCopied(false); setName("");
    });
  };
  const active = keys?.filter(key => !key.revoked && (key.expires_at === null || key.expires_at > now)) ?? [];
  return <div className="stack" data-testid="api-keys">
    <p className="section-desc">Another app on this computer can use MercurivOps with a key. It can never approve, merge, run, stop or delete anything,
      and it stops after 200 questions a day.</p>
    {made && <div className="banner stack" role="status">
      <strong>Your new key. You see it only now.</strong>
      <code>{made}</code>
      <span>Save it on the other app&apos;s own server, never in a web page or in GitHub.</span>
      <div className="row"><button type="button" className="primary" onClick={() => void navigator.clipboard.writeText(made).then(() => setCopied(true))}>
        {copied ? "Copied" : "Copy"}</button>
        <button type="button" className="ghost" onClick={() => setMade("")}>Done</button></div>
    </div>}
    {active.length > 0 && <ul className="tool-list" aria-label="Keys">
      {active.map(key => <li key={key.id} className="row">
        <strong>{key.name}</strong> <code>{key.prefix}…</code>
        <small className="muted">{key.scopes.map(word).join(". ")}. {key.expires_at === null ? "Has no end."
          : `Ends ${new Date(key.expires_at * 1000).toLocaleDateString()}.`}</small>
        {removing === key.id ? <>
          <button type="button" className="danger" disabled={working} onClick={() => void act(async () => { await post(`${url}/${key.id}/revoke`, {}); setRemoving(""); })}>
            Remove it now</button>
          <button type="button" className="ghost" onClick={() => setRemoving("")}>Keep it</button>
        </> : <button type="button" className="ghost" disabled={working} aria-label={`Remove ${key.name}`} onClick={() => setRemoving(key.id)}>Remove</button>}
      </li>)}
    </ul>}
    {keys && active.length === 0 && !made && <p className="muted">There is no key.</p>}
    <form className="stack" onSubmit={make}>
      <label>Name of the other app<input required maxLength={80} value={name} autoComplete="off" onChange={event => setName(event.target.value)} /></label>
      <fieldset className="stack"><legend>What may it do?</legend>
        {RIGHTS.map(([id, text]) => <label key={id} className="row"><input type="checkbox" checked={rights.includes(id)}
          onChange={event => setRights(event.target.checked ? [...rights, id] : rights.filter(item => item !== id))} />{text}</label>)}
      </fieldset>
      <label>It ends after<select value={days} onChange={event => setDays(Number(event.target.value))}>
        {[1, 30, 90].map(count => <option key={count} value={count}>{count} day{count === 1 ? "" : "s"}</option>)}</select></label>
      <div className="row"><button type="submit" className="primary" disabled={working || !name.trim() || rights.length === 0}>Make a key</button></div>
    </form>
    {error && <div className="error" role="alert">{error}</div>}
  </div>;
}
