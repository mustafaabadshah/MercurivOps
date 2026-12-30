"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import { ModelSettingsData } from "../../app/model-settings";
import { failureMessage, load, put } from "../../lib/workspace-api";
import { CustomServer } from "./custom-server";

export type ModelReadiness = {
  state: string; reason: string; ready_to_attempt: boolean; externally_verified: boolean;
  effective_provider: string | null; effective_model: string | null; tool_calling: boolean;
  unreachable_at?: string;
};

export function ModelSetup({ base, close, configured, advanced, reason }: {
  base: string; close: () => void; configured: () => Promise<void>; advanced: () => void; reason?: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const userPicked = useRef(false);
  const [settings, setSettings] = useState<ModelSettingsData>();
  const [provider, setProvider] = useState("local");
  const [model, setModel] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const selected = settings?.providers.find(item => item.id === provider);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    dialog.current?.showModal();
    const abort = new AbortController();
    void load<ModelSettingsData>(base + "/model", abort.signal).then(data => {
      setSettings(data);
      if (!userPicked.current) {
        setProvider(data.provider);
        const current = data.providers.find(item => item.id === data.provider);
        setModel(data.provider === "local" ? "" : (data.model || current?.default_model || current?.models?.[0] || ""));
      }
    }).catch(error => { if (!abort.signal.aborted) setError(failureMessage(error)); });
    return () => { abort.abort(); previous?.focus(); };
  }, [base]);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const form = event.currentTarget;
    const key = String(new FormData(form).get("key") || "").trim();
    setBusy(true); setError("");
    try {
      await put(base + "/model", { provider, model: provider === "local" ? "" : model.trim(), ...(key ? { key } : {}) });
      form.reset();
      await configured();
      close();
    } catch (error) { setError(failureMessage(error)); }
    finally { setBusy(false); }
  }
  return <dialog ref={dialog} className="model-setup" aria-labelledby="model-setup-title"
    onKeyDown={event => {
      if (event.key !== "Tab") return;
      const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
        "button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex='0']",
      )).filter(element => element.getClientRects().length > 0);
      const first = controls[0], last = controls.at(-1);
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    }}
    onCancel={event => { event.preventDefault(); if (!busy) close(); }}>
    <div className="stack">
      <h2 id="model-setup-title">Set up a model</h2>
      <p>Your question stays in this conversation. Setup does not call the provider.</p>
      {reason && <p role="status">{reason}</p>}
      {error && <p role="alert" className="banner error">{error}</p>}
      {settings?.can_configure === false && <p>Only the workspace owner can change model configuration.</p>}
      {settings && <><label htmlFor="model-setup-provider">Provider</label>
        <select id="model-setup-provider" value={provider} disabled={busy} onChange={event => {
          userPicked.current = true;
          const nextId = event.target.value;
          const next = settings.providers.find(item => item.id === nextId);
          setProvider(nextId);
          setModel(nextId === "local" ? "" : (next?.default_model || next?.models?.[0] || ""));
        }}>{settings.providers.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select></>}
      {!settings && <p role="status">Loading available configurations…</p>}
      {/* Its own form: the models come from the server, after the address and key. */}
      {settings && provider === "custom" && <CustomServer base={base} settings={settings}
        disabled={settings.can_configure === false}
        changed={async updated => { setSettings(updated); await configured(); }} />}
      {settings && (provider !== "custom" || selected?.preset) && <form className="stack" onSubmit={submit}>
        {provider !== "local" ? <>
          <label>Model ID<input value={model} onChange={event => setModel(event.target.value)} maxLength={200}
            list="model-setup-suggestions" required autoComplete="off" disabled={busy} /></label>
          <datalist id="model-setup-suggestions">{selected?.models?.map(item => <option key={item} value={item} />)}</datalist>
          <label>Workspace API key<input name="key" type="password" autoComplete="off" disabled={busy}
            placeholder={selected?.has_key ? "Saved key will be kept" : "Enter your provider key"}
            required={selected?.requires_key !== false && !selected?.has_key} /></label>
          <p className="muted">Saved locally as configuration, not verified connectivity. Your provider may bill when you send a message.</p>
        </> : <p>Evidence only. This does not provide model reasoning or call a paid model.</p>}
        <button className="primary" disabled={busy || settings.can_configure === false}>Save and return</button>
      </form>}
      <div className="row"><button type="button" className="ghost" disabled={busy} onClick={close}>Cancel</button>
        <button type="button" className="ghost" disabled={busy} onClick={advanced}>Advanced model settings</button></div>
    </div>
  </dialog>;
}
