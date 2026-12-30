"use client";

import { FormEvent, useEffect, useState } from "react";
import { CustomServer } from "../components/workspace/custom-server";

export type ProviderInfo = {
  id: string;
  label: string;
  has_key: boolean;
  server_key: boolean;
  requires_key?: boolean;
  protocol?: string;
  default_model: string;
  models?: string[];
  capabilities?: string[];
  preset?: boolean;
};

export type ModelSettingsData = {
  configured?: boolean;
  can_configure?: boolean;
  provider: string;
  model: string;
  providers: ProviderInfo[];
  custom_server?: { address: string; model: string; agent_steps: boolean; checked_at: number } | null;
};

export type RouteRule = {
  task_type: "chat" | "planning" | "coding" | "review";
  provider: string;
  model: string;
  fallback_provider: string;
  fallback_model: string;
};

type Props = {
  base: string;
  owner: boolean;
  blocked: boolean;
  load: <T>(path: string) => Promise<T>;
  save: <T>(path: string, fields: object) => Promise<T>;
  onActive: (label: string) => void;
};

const TASK_LABELS: Record<RouteRule["task_type"], { title: string; hint: string }> = {
  chat: { title: "Conversational Q&A", hint: "General repository questions and intent" },
  planning: { title: "Architecture & Planning", hint: "Structured execution plans and trade-offs" },
  coding: { title: "Software Engineering", hint: "Multi-file implementation and refactoring" },
  review: { title: "CI/CD & Security Review", hint: "Workflow diagnostics and security checks" },
};

function activeLabel(settings: ModelSettingsData) {
  if (settings.configured === false) return "No model configured";
  const active = settings.providers.find(item => item.id === settings.provider);
  if (!active) return "Unavailable provider";
  if (active.id === "openai" && !settings.model && !active.default_model) return "Local evidence";
  return settings.model ? `${active.label} · ${settings.model}` : active.label;
}

export default function ModelSettings({ base, owner, blocked, load, save, onActive }: Props) {
  const [settings, setSettings] = useState<ModelSettingsData>();
  const [routes, setRoutes] = useState<RouteRule[]>([]);
  const [draft, setDraft] = useState({ provider: "", model: "" });
  const [customModel, setCustomModel] = useState(false);
  const [pending, setPending] = useState(false);
  const [savingRoutes, setSavingRoutes] = useState(false);
  const [notice, setNotice] = useState("");
  const [isError, setIsError] = useState(false);

  const modelPath = `${base}/model`;
  const routesPath = `${base}/routes`;
  const selectedProvider = settings?.providers.find(item => item.id === draft.provider);

  useEffect(() => {
    let active = true;
    Promise.all([
      load<ModelSettingsData>(modelPath),
      load<{ routes: RouteRule[] }>(routesPath),
    ])
      .then(([modelData, routeData]) => {
        if (!active) return;
        setSettings(modelData);
        const currentProv = modelData.providers.find(p => p.id === modelData.provider);
        const knownModels = currentProv?.models || [];
        const initialModel = modelData.model || currentProv?.default_model || knownModels[0] || "";
        setDraft({ provider: modelData.provider, model: initialModel });
        setCustomModel(Boolean(initialModel && knownModels.length > 0 && !knownModels.includes(initialModel)));
        setRoutes(routeData.routes);
        onActive(activeLabel(modelData));
      })
      .catch(error => {
        if (active) {
          setIsError(true);
          setNotice(error instanceof Error ? error.message : "Failed to load model settings.");
        }
      });
    return () => { active = false; };
  }, [modelPath, routesPath, load, onActive]);

  async function updateProvider(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    const key = String(values.get("key") || "").trim();
    const remove = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "remove";
    setPending(true);
    setNotice("");
    setIsError(false);
    try {
      const updated = await save<ModelSettingsData>(modelPath, {
        provider: draft.provider,
        model: draft.model.trim(),
        ...(remove ? { remove_key: true } : key ? { key } : {}),
      });
      setSettings(updated);
      form.reset();
      setDraft({ provider: updated.provider, model: updated.model });
      onActive(activeLabel(updated));
      setNotice(remove ? "Workspace key removed." : "Configuration saved. Provider connectivity has not been verified.");
    } catch (error) {
      setIsError(true);
      setNotice(error instanceof Error ? error.message : "Provider connection could not be saved.");
    } finally {
      setPending(false);
    }
  }

  async function saveRouting(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSavingRoutes(true);
    setNotice("");
    setIsError(false);
    try {
      const updated = await save<{ routes: RouteRule[] }>(routesPath, { routes });
      setRoutes(updated.routes);
      setNotice("Task-based API routing saved.");
    } catch (error) {
      setIsError(true);
      setNotice(error instanceof Error ? error.message : "API routing could not be saved.");
    } finally {
      setSavingRoutes(false);
    }
  }

  function patchRoute(index: number, patch: Partial<RouteRule>) {
    setRoutes(prev => prev.map((item, idx) => (idx === index ? { ...item, ...patch } : item)));
  }

  function keyBadge(item: ProviderInfo) {
    if (item.id === "local" || item.requires_key === false) return { text: "No key required", tone: "success" };
    if (item.has_key) return { text: "Workspace BYOK", tone: "accent" };
    if (item.server_key) return { text: "Server key", tone: "success" };
    return { text: "Key needed", tone: "" };
  }

  return (
    <div className="stack">
      {notice && (
        <div className={`banner ${isError ? "error" : ""}`} role="status">
          {notice}
        </div>
      )}

      <div className="card">
        <div className="card-header">
          <div>
            <h2>LLM Gateway &amp; Provider Catalog</h2>
            <p className="muted">
              Connect OpenAI, Anthropic, Groq, Google Gemini, BytePlus Seed (ModelArk), OpenRouter,
              DeepSeek, Mistral, OmniRoute, or a custom OpenAI-compatible endpoint.
            </p>
          </div>
          {settings && <span className="pill accent">{activeLabel(settings)}</span>}
        </div>

        {settings && (
          <div className="grid-3" style={{ marginBottom: 18 }}>
            {settings.providers.map(item => {
              const badge = keyBadge(item);
              const selected = draft.provider === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  disabled={!owner || blocked || pending}
                  className={`provider-card ${selected ? "selected" : ""}`}
                  onClick={() => {
                    const known = item.models || [];
                    const nextModel = item.id === settings.provider
                      ? (settings.model || item.default_model || known[0] || "")
                      : (item.default_model || known[0] || "");
                    setDraft({ provider: item.id, model: nextModel });
                    setCustomModel(Boolean(nextModel && known.length > 0 && !known.includes(nextModel)));
                  }}
                >
                  <div className="row" style={{ justifyContent: "space-between", width: "100%" }}>
                    <strong>{item.label}</strong>
                    <span className={`pill ${badge.tone}`}>{badge.text}</span>
                  </div>
                  <span className="muted" style={{ fontSize: 12 }}>
                    {(item.capabilities || []).join(" · ") || item.protocol || "openai"}
                  </span>
                </button>
              );
            })}
          </div>
        )}

        {settings && owner && selectedProvider?.id === "custom" && (
          <div style={{ maxWidth: 560 }}>
            <CustomServer base={base} settings={settings} disabled={blocked} changed={updated => {
              setSettings(updated);
              setDraft({ provider: "custom", model: updated.custom_server?.model ?? "" });
              onActive(activeLabel(updated));
            }} />
          </div>
        )}

        {settings && owner && selectedProvider && (selectedProvider.id !== "custom" || selectedProvider.preset) && (
          <form onSubmit={updateProvider} className="stack" style={{ maxWidth: 560 }}>
            {selectedProvider.id !== "local" && (
              <>
                <div className="field">
                  <label htmlFor="model-id">Supported Model ({selectedProvider.label})</label>
                  {(selectedProvider.models && selectedProvider.models.length > 0) && (
                    <select
                      id="model-select"
                      value={customModel ? "__custom__" : (draft.model || selectedProvider.models[0])}
                      onChange={event => {
                        const val = event.target.value;
                        if (val === "__custom__") {
                          setCustomModel(true);
                          setDraft({ ...draft, model: "" });
                        } else {
                          setCustomModel(false);
                          setDraft({ ...draft, model: val });
                        }
                      }}
                    >
                      {selectedProvider.models.map(m => (
                        <option key={m} value={m}>{m}</option>
                      ))}
                      <option value="__custom__">Custom model ID…</option>
                    </select>
                  )}
                  {(customModel || !selectedProvider.models?.length) && (
                    <input
                      id="model-id"
                      name="model"
                      value={draft.model}
                      maxLength={200}
                      autoComplete="off"
                      required={!selectedProvider.default_model}
                      placeholder={selectedProvider.default_model || "Enter an exact model ID"}
                      onChange={event => setDraft({ ...draft, model: event.target.value })}
                    />
                  )}
                </div>
                <div className="field">
                  <label htmlFor="provider-key">
                    Workspace API Key {selectedProvider.requires_key === false ? "(Optional)" : ""}
                  </label>
                  <input
                    id="provider-key"
                    key={selectedProvider.id}
                    type="password"
                    name="key"
                    minLength={12}
                    maxLength={512}
                    placeholder={
                      selectedProvider.has_key
                        ? "Encrypted key saved in workspace (leave blank to keep)"
                        : "Paste provider API key"
                    }
                    autoComplete="new-password"
                  />
                </div>
              </>
            )}
            <div className="row">
              <button className="primary" disabled={blocked || pending}>
                {pending ? "Saving…" : `Activate ${selectedProvider.label}`}
              </button>
              {selectedProvider.has_key && (
                <button
                  className="danger"
                  disabled={blocked || pending}
                  value="remove"
                  formNoValidate
                >
                  Remove saved key
                </button>
              )}
            </div>
          </form>
        )}
      </div>

      <div className="card">
        <div className="card-header">
          <div>
            <h2>Task-Based API Routing &amp; Fallbacks</h2>
            <p className="muted">
              Route different engineering tasks to specialized models with automatic fallback when a primary provider is unavailable.
            </p>
          </div>
        </div>

        {settings && (
          <form onSubmit={saveRouting} className="stack">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Task</th>
                    <th>Primary Provider</th>
                    <th>Primary Model</th>
                    <th>Fallback Provider</th>
                    <th>Fallback Model</th>
                  </tr>
                </thead>
                <tbody>
                  {routes.map((route, index) => {
                    const meta = TASK_LABELS[route.task_type];
                    return (
                      <tr key={route.task_type}>
                        <td>
                          <strong>{meta.title}</strong>
                          <div className="muted" style={{ fontSize: 11.5 }}>{meta.hint}</div>
                        </td>
                        <td>
                          <select
                            disabled={!owner || savingRoutes}
                            value={route.provider}
                            onChange={e => {
                              const nextProv = settings.providers.find(p => p.id === e.target.value);
                              const firstModel = nextProv?.default_model || nextProv?.models?.[0] || "";
                              patchRoute(index, { provider: e.target.value, model: firstModel });
                            }}
                          >
                            <option value="">Use workspace default</option>
                            {settings.providers.map(p => (
                              <option key={p.id} value={p.id}>{p.label}</option>
                            ))}
                          </select>
                        </td>
                        <td>
                          {(() => {
                            const p = settings.providers.find(item => item.id === route.provider);
                            const list = p?.models || [];
                            if (list.length > 0 && (!route.model || list.includes(route.model))) {
                              return (
                                <select
                                  disabled={!owner || savingRoutes || !route.provider || route.provider === "local"}
                                  value={route.model || list[0]}
                                  onChange={e => patchRoute(index, { model: e.target.value })}
                                >
                                  {list.map(m => <option key={m} value={m}>{m}</option>)}
                                </select>
                              );
                            }
                            return (
                              <input
                                disabled={!owner || savingRoutes || !route.provider || route.provider === "local"}
                                value={route.model}
                                placeholder="Default / auto"
                                onChange={e => patchRoute(index, { model: e.target.value })}
                              />
                            );
                          })()}
                        </td>
                        <td>
                          <select
                            disabled={!owner || savingRoutes || !route.provider}
                            value={route.fallback_provider}
                            onChange={e => {
                              const nextProv = settings.providers.find(p => p.id === e.target.value);
                              const firstModel = nextProv?.default_model || nextProv?.models?.[0] || "";
                              patchRoute(index, { fallback_provider: e.target.value, fallback_model: firstModel });
                            }}
                          >
                            <option value="">None</option>
                            {settings.providers.map(p => (
                              <option key={p.id} value={p.id}>{p.label}</option>
                            ))}
                          </select>
                        </td>
                        <td>
                          {(() => {
                            const p = settings.providers.find(item => item.id === route.fallback_provider);
                            const list = p?.models || [];
                            if (list.length > 0 && (!route.fallback_model || list.includes(route.fallback_model))) {
                              return (
                                <select
                                  disabled={!owner || savingRoutes || !route.fallback_provider || route.fallback_provider === "local"}
                                  value={route.fallback_model || list[0]}
                                  onChange={e => patchRoute(index, { fallback_model: e.target.value })}
                                >
                                  {list.map(m => <option key={m} value={m}>{m}</option>)}
                                </select>
                              );
                            }
                            return (
                              <input
                                disabled={!owner || savingRoutes || !route.fallback_provider || route.fallback_provider === "local"}
                                value={route.fallback_model}
                                placeholder="Fallback model"
                                onChange={e => patchRoute(index, { fallback_model: e.target.value })}
                              />
                            );
                          })()}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {owner && (
              <div className="row">
                <button className="primary" disabled={blocked || savingRoutes}>
                  {savingRoutes ? "Saving routes…" : "Save API routing"}
                </button>
              </div>
            )}
          </form>
        )}
      </div>
    </div>
  );
}
