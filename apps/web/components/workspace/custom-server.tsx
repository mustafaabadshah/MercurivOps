"use client";

import { FormEvent, useState } from "react";
import type { ModelSettingsData } from "../../app/model-settings";
import { failureMessage, post, put, request } from "../../lib/workspace-api";

export type ServerModel = { id: string; tools: boolean | null; price: string | null; region: string | null };
export type ServerModels = { address: string; models: ServerModel[]; current: string };

/** The server's models, with what it says about each. Nothing is shown that the server did not say. */
export function ModelList({ models, selected, choose, disabled }: {
  models: ServerModel[]; selected: string; choose: (id: string) => void; disabled: boolean;
}) {
  const [term, setTerm] = useState("");
  const found = models.filter(item => item.id.toLowerCase().includes(term.trim().toLowerCase()));
  return <div className="stack">
    {models.length > 6 && <label>Find a model<input type="search" value={term}
      onChange={event => setTerm(event.target.value)}
      onKeyDown={event => { if (event.key === "Enter") event.preventDefault(); }} /></label>}
    <ul className="model-list" aria-label="Models on this server">
      {found.map(item => <li key={item.id}>
        <button type="button" className="ghost model-option" aria-pressed={item.id === selected} disabled={disabled}
          onClick={() => choose(item.id)}>
          <span>{item.id}</span>
          <small className="muted">{[item.tools === true ? "Can use tools" : item.tools === false ? "No tools" : "",
            item.region, item.price].filter(Boolean).join(" · ")}</small>
        </button></li>)}
    </ul>
    {!found.length && <p className="muted" role="status">No model name contains “{term}”.</p>}
  </div>;
}

/** Connect a server that speaks the OpenAI API: its address, your key, then one of the models it lists. */
export function CustomServer({ base, settings, disabled, changed }: {
  base: string; settings: ModelSettingsData; disabled: boolean;
  changed: (settings: ModelSettingsData) => void | Promise<void>;
}) {
  const saved = settings.custom_server;
  const [address, setAddress] = useState(saved?.address ?? "");
  const [key, setKey] = useState("");
  const [list, setList] = useState<ServerModel[]>();
  const [picked, setPicked] = useState(saved?.model ?? "");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const sameServer = Boolean(saved && saved.address === address.trim());

  async function act(name: string, work: () => Promise<void>) {
    if (busy) return;
    setBusy(name); setError(""); setNotice("");
    try { await work(); }
    catch (error) { setError(failureMessage(error)); }
    finally { setBusy(""); }
  }
  const fields = () => ({ address: address.trim(), ...(key.trim() ? { key: key.trim() } : {}) });
  function showModels(event: FormEvent) {
    event.preventDefault();
    void act("list", async () => {
      const result = await post<ServerModels>(base + "/model/server/models", fields());
      setAddress(result.address); setList(result.models);
      setPicked(result.models.some(item => item.id === picked) ? picked : result.current);
    });
  }
  const connect = () => act("connect", async () => {
    const result = await put<ModelSettingsData>(base + "/model/server", { ...fields(), model: picked });
    setKey(""); setAddress(result.custom_server?.address ?? address);
    setNotice(result.custom_server?.agent_steps
      ? "Connected. The model used a test tool, so it can do plans and agent steps."
      : "Connected for chat only: the model did not use the test tool, so plans and agent steps are off for it.");
    await changed(result);
  });
  const remove = () => act("remove", async () => {
    const result: ModelSettingsData = await (await request(base + "/model/server", {}, "DELETE")).json();
    setAddress(""); setKey(""); setList(undefined); setPicked("");
    setNotice("The server and its key were removed.");
    await changed(result);
  });

  return <div className="stack custom-server">
    <p className="muted">Any server with an OpenAI-compatible API. Your questions and repository evidence are sent to it.</p>
    {saved && <p role="status">Connected: <strong>{saved.model}</strong> on {saved.address}
      {saved.agent_steps ? "" : " (chat only)"}</p>}
    <form className="stack" onSubmit={showModels}>
      <label>Server address<input value={address} required maxLength={300} autoComplete="off" disabled={disabled || Boolean(busy)}
        placeholder="https://models.example.com/v1"
        onChange={event => { setAddress(event.target.value); setList(undefined); }} /></label>
      <label>API key<input type="password" value={key} maxLength={512} autoComplete="new-password"
        disabled={disabled || Boolean(busy)} onChange={event => setKey(event.target.value)}
        placeholder={sameServer ? "Saved key will be used" : "Paste the server's API key"} /></label>
      <button className={list ? "ghost" : "primary"} disabled={disabled || Boolean(busy)}>{busy === "list" ? "Asking the server…" : "Show models"}</button>
    </form>
    {error && <p role="alert" className="banner error">{error}</p>}
    {list && <>
      <ModelList models={list} selected={picked} choose={setPicked} disabled={disabled || Boolean(busy)} />
      <p className="muted">Connecting sends one tiny test message to the model, which uses a little of your credit.</p>
      <button type="button" className="primary" disabled={disabled || Boolean(busy) || !picked} onClick={() => void connect()}>
        {busy === "connect" ? "Testing the model…" : "Connect"}</button>
    </>}
    {notice && <p role="status" className="banner">{notice}</p>}
    {saved && <button type="button" className="ghost" disabled={disabled || Boolean(busy)} onClick={() => void remove()}>
      Remove this server</button>}
  </div>;
}
