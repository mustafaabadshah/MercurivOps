"use client";

import { useCallback, useEffect, useState } from "react";
import { failureMessage, load, Project } from "../../lib/workspace-api";
import type { ModelReadiness } from "./model-setup";
import { aboutLogs, AppLogs } from "./app-logs";
import { AppSecurity } from "./app-security";
import { AppServices } from "./app-services";
import { AppSettings } from "./app-settings";
import { DataDrift } from "./data-drift";
import { ProjectsOverview } from "./projects-overview";
import { TestCopy } from "./test-copy";
import { ToolRow } from "./tool-row";

type Tone = "success" | "warn" | "info";
/** One tool, as the check that just ran found it. */
type Found = { state: string; tone?: Tone; about: string; link?: { href: string; text: string } };
type Row = Found & { at?: number };
type Step = { id: number; at: number; what: string; who: string; failed: boolean; note: string; version: string; link: string };
type Running = { url: string; version: string; answers: boolean };

const short = (commit?: string) => (commit ?? "").slice(0, 7);
const when = (seconds: number) => new Date(seconds * 1000)
  .toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
const working = (about: string, link?: Found["link"]): Found => ({ state: "Working", tone: "success", about, link });
const off = (about: string): Found => ({ state: "Off", about });
const unset = (about: string): Found => ({ state: "Not set up", about });
const problem = (about: string): Found => ({ state: "Problem", tone: "warn", about });
const starting = (about: string): Found => ({ state: "Starting", tone: "info", about });

/** Everything about one project on one page: what is running, which tools work, and what happened. */
export function ProjectView({ base, projects, projectId, choose, openConnections, ask }: {
  base: string; projects: Project[]; projectId: string; choose: (id: string) => void; openConnections: () => void; ask: (text: string) => void;
}) {
  return <div className="workspace-sections">
    <label className="standalone-field">Project
      <select value={projectId} onChange={event => choose(event.target.value)}>
        <option value="">All projects</option>
        {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
      </select>
    </label>
    {projectId ? <Status key={projectId} base={base} project={projectId} openConnections={openConnections} ask={ask} />
      : <ProjectsOverview base={base} projects={projects} choose={choose} />}
  </div>;
}

type Numbers = { days: number; live: number; failed: number; stops: number; down_seconds: number; down_now: boolean; to_live_seconds: number | null };
const long = (seconds: number) => seconds < 90 ? `${seconds} seconds` : seconds < 7200 ? `${Math.round(seconds / 60)} minutes` : seconds < 172800
  ? `${(seconds / 3600).toFixed(1)} hours` : `${(seconds / 86400).toFixed(1)} days`;

function Status({ base, project, openConnections, ask }: { base: string; project: string; openConnections: () => void; ask: (text: string) => void }) {
  const root = `${base}/projects/${encodeURIComponent(project)}`;
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [apps, setApps] = useState<Record<string, Running | null>>({});
  const [steps, setSteps] = useState<Step[] | null>(null);
  const [error, setError] = useState("");
  const [round, setRound] = useState(0);
  const [logs, setLogs] = useState(false);
  const [numbers, setNumbers] = useState<Numbers | null>(null);
  const running = useCallback((place: string, found: Running | null) =>
    setApps(current => ({ ...current, [place]: found })), []);

  useEffect(() => {
    let current = true;
    setRows({}); setApps({}); setError("");
    load<{ events: Step[]; numbers?: Numbers }>(`${root}/timeline`)
      .then(found => { if (current) { setSteps(found.events); setNumbers(found.numbers ?? null); } })
      .catch(failure => { if (current) { setSteps([]); setError(failureMessage(failure)); } });
    for (const tool of TOOLS) {
      tool.check(root, base, running)
        .catch((failure): Found => problem(failureMessage(failure)))
        .then(found => { if (current) setRows(all => ({ ...all, [tool.id]: { ...found, at: Date.now() / 1000 } })); });
    }
    return () => { current = false; };
  }, [root, base, round, running]);

  const places = Object.entries(apps).filter((entry): entry is [string, Running] => entry[1] !== null);
  return <>
    <section className="card stack" aria-label="Your app" data-testid="project-app">
      <strong>Your app</strong>
      {places.map(([place, app]) => <p key={place}>
        <span className={`pill ${app.answers ? "success" : "warn"}`}>{app.answers ? "Running" : "Not answering"}</span> Version <code>{app.version || "unknown"}</code> {place}.{" "}
        <a href={app.url} target="_blank" rel="noreferrer">Open the app</a>
      </p>)}
      {places.length === 0 && <p className="muted">{rows.docker && rows.kubernetes
        ? "The app is not answering anywhere right now. Ask in chat to run it." : "Checking…"}</p>}
      <TestCopy key={round} base={base} project={project} />
    </section>

    {numbers && <section aria-label="Last 7 days" data-testid="project-numbers">
      <h2>Last {numbers.days} days</h2>
      <dl className="number-tiles">
        <div><dt>Versions put live</dt><dd>{numbers.live}</dd></div>
        <div><dt>Starts that failed</dt><dd>{numbers.failed}</dd></div>
        <div><dt>Time down</dt><dd>{numbers.stops ? long(numbers.down_seconds) : "None"}</dd>
          <small className="muted">{numbers.stops ? `${numbers.stops} stop${numbers.stops === 1 ? "" : "s"}${numbers.down_now ? ", down now" : ""}` : "No stop was seen"}</small></div>
        <div><dt>From change to live</dt><dd>{numbers.to_live_seconds === null ? "–" : long(numbers.to_live_seconds)}</dd><small className="muted">Half of them were faster</small></div>
      </dl>
      <small className="muted">Counted from the records. Stops are seen only while MercurivOps is open.</small>
    </section>}

    <section className="card stack" aria-label="Security"><AppSecurity key={round} base={base} project={project} ask={ask} /></section>

    <section className="card stack" aria-label="Settings and keys">
      <details><summary><strong>Settings and keys</strong></summary>
        <AppSettings base={base} project={project} /></details>
    </section>

    <section className="card stack" aria-label="Database"><strong>Database</strong><AppServices key={round} base={base} project={project} alone /></section>

    <section className="card stack" aria-label="Logs"><details onToggle={event => setLogs(event.currentTarget.open)}>
      <summary><strong>Logs</strong></summary>{logs && <AppLogs key={round} base={base} project={project} ask={lines => ask(aboutLogs(lines))} />}</details></section>

    <section className="card stack drift-card" aria-label="New data"><DataDrift base={base} project={project} /></section>

    <section aria-label="Tools" data-testid="project-tools">
      <div className="section-row">
        <h2>Tools</h2>
        <div className="row">
          <button type="button" className="ghost" onClick={() => setRound(value => value + 1)}>Check again</button>
          <button type="button" className="ghost" onClick={openConnections}>Manage connections</button>
        </div>
      </div>
      <div className="tool-list">
        {TOOLS.map(tool => {
          const row = rows[tool.id];
          return <ToolRow key={tool.id} testId={`tool-${tool.id}`} logo={tool.logo} mark={tool.mark} name={tool.name}
            state={row?.state ?? "Checking…"} tone={row?.tone}
            about={row ? row.about : tool.what}
            actions={row?.link && <a href={row.link.href} target="_blank" rel="noreferrer">{row.link.text}</a>}>
            {row?.at && <small className="muted">Checked {when(row.at)}</small>}
          </ToolRow>;
        })}
      </div>
    </section>

    <section aria-label="What happened" data-testid="project-timeline">
      <h2>What happened</h2>
      {error && <div className="error" role="alert">{error}</div>}
      {steps === null && <p className="muted">Reading the records…</p>}
      {steps?.length === 0 && !error && <p className="muted">Nothing has happened in this project yet.</p>}
      {steps !== null && steps.length > 0 && <ol className="tool-list timeline">
        {steps.map(step => <li key={step.id} data-failed={step.failed || undefined}>
          <div className="row">
            <span className={`pill ${step.failed ? "danger" : step.who === "Auto-approve" ? "accent" : ""}`}>{step.who}</span>
            <strong>{step.what}</strong>
            {step.version && <code>{step.version}</code>}
            {step.link && <a href={step.link} target="_blank" rel="noreferrer">Open on GitHub</a>}
            <small className="muted">{when(step.at)}</small>
          </div>
          {step.note && <p className="muted">{step.note}</p>}
        </li>)}
      </ol>}
    </section>
  </>;
}

type Check = (root: string, base: string, running: (place: string, app: Running | null) => void) => Promise<Found>;
const TOOLS: { id: string; name: string; logo?: string; mark: string; what: string; check: Check }[] = [
  {
    id: "model", name: "AI model", mark: "AI", what: "Writes the answers and the file changes.",
    check: async (_root, base) => {
      const found = await load<ModelReadiness>(`${base}/model/readiness?task_type=chat`);
      if (!found.ready_to_attempt || found.unreachable_at) return problem(found.reason);
      return { state: "Ready", tone: "success", about: `${found.effective_provider} / ${found.effective_model}` };
    },
  },
  {
    id: "github", name: "GitHub", logo: "github", mark: "GH", what: "Holds your code, pull requests and checks.",
    check: async root => {
      const found = await load<{ commit: string; repository: string }>(`${root}/app-run/preview`);
      return working(`Read ${found.repository}. The latest version is ${short(found.commit)}.`);
    },
  },
  {
    id: "docker", name: "Docker", mark: "DO", what: "Runs your app on this computer.",
    check: async (root, _base, running) => {
      const found = await load<{ state: string; detail: string; commit?: string; url?: string; terraform?: boolean }>(
        `${root}/app-run`);
      running("on this computer (Docker)", found.url
        ? { url: found.url, version: short(found.commit), answers: found.state !== "UNHEALTHY" } : null);
      if (found.state === "UNAVAILABLE") return problem(found.detail);
      return working(found.url ? `Running your app${found.terraform ? ", managed by Terraform" : ""}.`
        : "Docker answers. The app is not running on it.");
    },
  },
  {
    id: "terraform", name: "Terraform", mark: "TF", what: "Plans and applies changes to where the app runs.",
    check: async root => {
      const found = await load<{ state: string; detail: string; version: string; manages: boolean }>(
        `${root}/app-run/terraform`);
      if (found.state === "NOT_INSTALLED") return unset("Terraform is not installed on this computer.");
      if (found.state === "UNAVAILABLE") return problem(found.detail);
      return working(`Version ${found.version}. ${found.manages ? "It manages your running app." : "It manages nothing yet."}`);
    },
  },
  {
    id: "kubernetes", name: "Kubernetes and Helm", mark: "K8", what: "Runs your app on a small cluster here.",
    check: async (root, _base, running) => {
      const found = await load<{ state: string; detail: string; url: string; missing: string; commit?: string }>(
        `${root}/app-run/kubernetes`);
      running("on Kubernetes", found.url ? { url: found.url, version: short(found.commit), answers: true } : null);
      if (found.missing) return unset(`The tool image ${found.missing} is not downloaded.`);
      if (found.state === "UNAVAILABLE") return problem(found.detail);
      if (found.state === "WORKING") return starting("Kubernetes is working on it.");
      return found.url ? working("Running your app.") : off("The app is not running on Kubernetes.");
    },
  },
  {
    id: "monitoring", name: "Prometheus and Grafana", logo: "grafana", mark: "PG", what: "Measures the app and draws graphs.",
    check: async root => {
      const found = await load<{ state: string; detail: string; dashboard: string }>(`${root}/monitoring`);
      if (found.state === "RUNNING") return working("Measuring your apps.", { href: found.dashboard, text: "Open graphs" });
      if (found.state === "STARTING") return starting("They are still starting.");
      if (found.state === "NOT_RUNNING") return off("Stopped. Start them in Connectors.");
      return problem(found.detail);
    },
  },
  {
    id: "mlflow", name: "MLflow", logo: "mlflow", mark: "ML", what: "Keeps a record of trained models.",
    check: async root => {
      const found = await load<{ state: string; detail: string; url: string }>(`${root}/model-tracking`);
      if (found.state === "RUNNING") return working("Keeping your model records.", { href: found.url, text: "Open MLflow" });
      if (found.state === "STARTING") return starting("It is still starting.");
      if (found.state === "NOT_RUNNING") return off("Stopped. Start it in Connectors.");
      return problem(found.detail);
    },
  },
  {
    id: "data", name: "DVC data versions", mark: "DV", what: "Keeps versions of your training data.",
    check: async root => {
      const found = await load<{ file: string; has_data: boolean; versions: unknown[]; detail?: string }>(`${root}/data`);
      if (!found.has_data) return unset("This project has no versioned data file.");
      if (found.detail) return problem(found.detail);
      return working(`${found.versions.length} saved version${found.versions.length === 1 ? "" : "s"} of ${found.file}.`);
    },
  },
  {
    id: "slack", name: "Slack alerts", logo: "slack", mark: "SL", what: "Tells you when the app fails.",
    check: async root => {
      const found = await load<{ state: string; on: boolean; last: { sent: boolean; error?: string } | null }>(`${root}/slack`);
      if (found.state === "NOT_CONNECTED") return unset("Connect Slack in Connectors.");
      if (found.state === "PROBLEM") return problem("The last message could not be sent.");
      return found.on ? working("Alerts are on.") : off("Connected, but alerts are turned off.");
    },
  },
];
