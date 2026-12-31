"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Saved = { settings: { name: string; updated_at: number; made_here?: boolean }[]; suggested: Record<string, string>; model_key?: boolean };
type Needed = { commit: string; missing: string[] };

/** One value to type. It is sent once, cleared from the page, and never comes back. */
function ValueForm({ name = "", suggested = "", busy, onSave, onCancel }: {
  name?: string; suggested?: string; busy: boolean; onSave: (name: string, value: string) => Promise<boolean>; onCancel?: () => void;
}) {
  const [typed, setTyped] = useState(name);
  const [value, setValue] = useState(suggested);
  return <form className="row setting-form" autoComplete="off" onSubmit={event => {
    event.preventDefault();
    void onSave(typed, value).then(saved => { setValue(""); if (saved && !name) setTyped(""); });
  }}>
    {name ? <code>{name}</code> : <label>Name
      <input required value={typed} placeholder="OPENAI_API_KEY" spellCheck={false} autoCapitalize="characters"
        onChange={event => setTyped(event.target.value.toUpperCase())} /></label>}
    <label>{name ? `Value of ${name}` : "Value"}
      <input required type={suggested ? "text" : "password"} autoComplete="new-password" value={value}
        onChange={event => setValue(event.target.value)} /></label>
    <button type="submit" className="primary" disabled={busy || !typed.trim() || !value.trim()}>Save</button>
    {onCancel && <button type="button" className="ghost" onClick={onCancel}>Cancel</button>}
  </form>;
}

/** The project's keys: typed here, stored encrypted, given to the app when it starts, and never shown again. */
export function AppSettings({ base, project, expect, onChange }: {
  base: string; project: string; onChange?: (missing: string[]) => void;
  /** Names known before the code is merged, so they can be typed early. */
  expect?: readonly string[];
}) {
  const url = `${base}/projects/${encodeURIComponent(project)}/settings`;
  const [saved, setSaved] = useState<Saved | null>(null);
  const [needed, setNeeded] = useState<Needed | null>(null);
  const [neededError, setNeededError] = useState("");
  const [replacing, setReplacing] = useState("");
  const [removing, setRemoving] = useState("");
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  const look = useCallback(async () => {
    if (expect) return; // these names are fixed, so the code is not asked
    try { const found = await load<Needed>(`${url}/needed`); setNeeded(found); setNeededError(""); onChange?.(found.missing); }
    catch (failure) { setNeededError(failureMessage(failure)); }
  }, [url]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    load<Saved>(url).then(setSaved).catch(failure => setError(failureMessage(failure)));
    void look();
  }, [url, look]);

  const missing = expect ? saved && expect.filter(name => !saved.settings.some(item => item.name === name)) : needed?.missing;
  const left = missing?.join(",");
  const server = saved?.model_key && missing?.includes("OPENAI_API_KEY") ? new URL(saved.suggested.OPENAI_BASE_URL).hostname : "";
  useEffect(() => { if (expect && left !== undefined) onChange?.(left ? left.split(",") : []); }, [left]); // eslint-disable-line react-hooks/exhaustive-deps

  async function act(path: string, body: object, done: string) {
    setWorking(true); setError(""); setNote("");
    try {
      setSaved(await post<Saved>(`${url}${path}`, body));
      setReplacing(""); setRemoving(""); setNote(done);
      await look();
      return true;
    } catch (failure) { setError(failureMessage(failure)); return false; }
    finally { setWorking(false); }
  }
  const save = (name: string, value: string) => act("", { name, value }, `${name.trim()} is saved. The app gets it the next time it starts.`);

  return <div className="stack" data-testid="app-settings">
    <p className="muted">Type keys only here, never in chat. They are stored encrypted, given to your app when it starts,
      and never shown again. The AI model sees only the names.</p>
    {missing && missing.length > 0 && <div className="stack">
      <p className="banner warn" role="status">Your app asks for {missing.join(", ")}.</p>
      {server && <>
        <button type="button" className="primary" disabled={working} data-next-step="Give the app its key" data-next-priority={2}
          onClick={() => void act("/use-model-key", {}, "Your saved key is given to this app. The app gets it the next time it starts.")}>
          Use my saved key</button>
        <p className="muted">This is the key you already gave MercurivOps for {server}. The app then uses the same balance,
          and anyone who can open the app can spend from it. Or type another key:</p>
      </>}
      {missing.map(name => <ValueForm key={`${name}:${saved?.suggested[name] ?? ""}`} name={name} suggested={saved?.suggested[name]} busy={working} onSave={save} />)}
    </div>}
    {neededError && <p className="muted">The code could not be checked for missing keys. {neededError}</p>}
    {saved && saved.settings.length > 0 && <ul className="tool-list" aria-label="Saved settings">
      {saved.settings.map(item => <li key={item.name} className="stack">
        {replacing === item.name
          ? <ValueForm name={item.name} busy={working} onSave={save} onCancel={() => setReplacing("")} />
          : <div className="row"><code>{item.name}</code>
            <small className="muted">{item.made_here ? "Made by MercurivOps together with the database. It goes away with it."
              : `Saved ${new Date(item.updated_at * 1000).toLocaleDateString()}`}</small>
            {!item.made_here && <button type="button" className="ghost" disabled={working} onClick={() => setReplacing(item.name)}
              aria-label={`Replace ${item.name}`}>Replace</button>}
            {item.made_here ? null : removing === item.name
              ? <button type="button" className="ghost" disabled={working} onClick={() => void act("/remove", { name: item.name },
                `${item.name} is removed. A running app keeps it until it starts again.`)}>Yes, remove {item.name}</button>
              : <button type="button" className="ghost" disabled={working} onClick={() => setRemoving(item.name)}
                aria-label={`Remove ${item.name}`}>Remove</button>}
          </div>}
      </li>)}
    </ul>}
    {saved?.settings.length === 0 && missing?.length === 0 && <p className="muted">This app needs no keys right now.</p>}
    <details><summary>Add another setting</summary><ValueForm busy={working} onSave={save} /></details>
    {note && <p role="status">{note}</p>}
    {error && <div className="error" role="alert">{error}</div>}
  </div>;
}
