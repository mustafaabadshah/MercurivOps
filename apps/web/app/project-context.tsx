"use client";

import { ReactNode, useEffect, useState } from "react";

export type ProjectSummary = { id: string; name: string };
type ProjectEvidence = {
  revision: string;
  files_count: number;
  symbols_count: number;
  consistency_findings: { message?: string; path?: string }[];
};
type ProjectSources = {
  active_source_id: string | null;
  sources: { id: string; label: string; provider: string | null; commit_sha: string | null; stale: boolean; selectable: boolean }[];
};

export default function ProjectContext({ base, projects, active, load, openChat, localWorkspace, chooseSource }: {
  base: string;
  projects: ProjectSummary[];
  active: string;
  load: <T>(path: string) => Promise<T>;
  openChat: (projectId: string) => void;
  localWorkspace?: (projectId: string, reload: () => void) => ReactNode;
  chooseSource?: (projectId: string, sourceId: string) => Promise<unknown>;
}) {
  const [projectId, setSelected] = useState(active);
  const [evidence, setEvidence] = useState<ProjectEvidence | null>(null);
  const [error, setError] = useState("");
  const [sources, setSources] = useState<ProjectSources>();
  const [revision, setRevision] = useState(0);
  const [switching, setSwitching] = useState(false);
  useEffect(() => {
    if (!projectId) return;
    let current = true;
    const project = `${base}/projects/${encodeURIComponent(projectId)}`;
    Promise.all([load<ProjectEvidence>(project + "/intelligence"), load<ProjectSources>(project)]).then(([result, details]) => {
      if (current) { setEvidence(result); setSources(details); }
    }).catch(failure => {
      if (current) setError(failure instanceof Error ? failure.message : "Project evidence is unavailable.");
    });
    return () => { current = false; };
  }, [base, load, projectId, revision]);

  async function switchSource(sourceId: string) {
    if (!chooseSource || !sourceId) return;
    setSwitching(true);
    setError("");
    try {
      await chooseSource(projectId, sourceId);
      setEvidence(null);
      setRevision(value => value + 1);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Project source could not be selected.");
    } finally { setSwitching(false); }
  }

  function selectProject(id: string) {
    setSelected(id);
    setEvidence(null);
    setSources(undefined);
    setError("");
  }

  return <section className="project-library stack" aria-labelledby="saved-projects-heading">
    <h2 id="saved-projects-heading">Saved projects</h2>
    {projects.length === 0 ? <p className="muted">Projects onboarded through chat appear here.</p> : <>
      <div className="project-grid" aria-label="Saved project cards">
        {projects.map(project => <article className="project-tile" key={project.id}>
          <h3>{project.name}</h3>
          <div className="row"><button type="button" onClick={() => openChat(project.id)}>Open chat</button>
            <button type="button" className="ghost" aria-pressed={projectId === project.id}
              onClick={() => { if (projectId !== project.id) selectProject(project.id); }}>Details</button></div>
        </article>)}
      </div>
      <div className="standalone-field stack">
        <label htmlFor="saved-project">Project</label>
        <select id="saved-project" value={projectId} disabled={switching} onChange={event => selectProject(event.target.value)}>
          <option value="">Select a project</option>
          {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
      </div>
      {projectId && <button type="button" onClick={() => openChat(projectId)}>Open project chat</button>}
      {projectId && !error && !evidence && <p role="status">Loading project evidence…</p>}
      {error && <p role="alert">{error}</p>}
      {sources && sources.sources.length > 0 && <details>
        <summary>Project sources</summary>
        <ul>{sources.sources.map(item => <li key={item.id}>
          {item.label} · {item.provider ?? "Local"}{item.commit_sha && " · " + item.commit_sha.slice(0, 12)}
          {item.id === sources.active_source_id ? " · Active" : item.stale ? " · Stale" : ""}
          {chooseSource && item.selectable && item.id !== sources.active_source_id && <button disabled={switching}
            onClick={() => void switchSource(item.id)}>Activate source</button>}
        </li>)}</ul>
      </details>}
      {evidence && <div className="stack">
        <p>{evidence.files_count} indexed files · {evidence.symbols_count} symbols</p>
        {evidence.revision !== "HEAD" && <p>Revision <code>{evidence.revision.slice(0, 12)}</code></p>}
        {evidence.consistency_findings.length > 0 && <ul>{evidence.consistency_findings.slice(0, 10).map((finding, index) =>
          <li key={index}>{finding.path && <code>{finding.path}</code>} {finding.message}</li>)}</ul>}
      </div>}
      {projectId && localWorkspace?.(projectId, () => setRevision(value => value + 1))}
    </>}
  </section>;
}
