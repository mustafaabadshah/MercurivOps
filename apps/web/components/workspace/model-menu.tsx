"use client";

import { useRef, useState } from "react";
import type { ModelSettingsData } from "../../app/model-settings";
import { failureMessage, post, put } from "../../lib/workspace-api";
import { ModelList, ServerModel, ServerModels } from "./custom-server";

/** Switch between the connected server's models from the message box. */
export function ModelMenu({ base, model, busy, changed }: {
  base: string; model: string; busy: boolean; changed: () => Promise<void>;
}) {
  const menu = useRef<HTMLDetailsElement>(null);
  const [list, setList] = useState<ServerModel[]>();
  const [saved, setSaved] = useState("");
  const [testing, setTesting] = useState(false);
  const [error, setError] = useState("");
  async function open() {
    setError("");
    try {
      const result = await post<ServerModels>(base + "/model/server/models", {});
      setList(result.models); setSaved(result.current);
    } catch (error) { setError(failureMessage(error)); }
  }
  async function choose(id: string) {
    if (testing || id === saved) return;
    setTesting(true); setError("");
    try {
      const result = await put<ModelSettingsData>(base + "/model/server", { model: id });
      setSaved(result.custom_server?.model ?? id);
      await changed();
      if (menu.current) menu.current.open = false;
    } catch (error) { setError(failureMessage(error)); }
    finally { setTesting(false); }
  }
  const name = model.split("/").at(-1) || model;
  return <details className="conversation-options model-menu" data-menu ref={menu}
    onToggle={event => { if (event.currentTarget.open) void open(); }}>
    <summary aria-label={`Model: ${model}`} title={model}><span>{name}</span></summary>
    <div className="conversation-options-panel stack">
      <strong>Model for this workspace</strong>
      {saved && saved !== model && <p className="muted">A task rule in Settings uses {model} for this kind of question.</p>}
      {error && <p role="alert" className="banner error">{error}</p>}
      {testing && <p role="status">Testing the model…</p>}
      {list ? <ModelList models={list} selected={saved} choose={id => void choose(id)} disabled={testing || busy} />
        : !error && <p role="status">Asking the server…</p>}
      <p className="muted">Switching sends one tiny test message to the new model.</p>
    </div>
  </details>;
}
