"use client";

import { ReactNode, useEffect, useState, useRef } from "react";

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

export default function ProjectContext({ base, projects, active, select, load, openChat, localWorkspace, chooseSource }: {
  base: string;
  projects: ProjectSummary[];
  active: string;
  select: (id: string) => void;
  load: <T>(path: string) => Promise<T>;
  openChat: (projectId: string) => void;
  localWorkspace?: (projectId: string, reload: () => void) => ReactNode;
  chooseSource?: (projectId: string, sourceId: string) => Promise<unknown>;
}) {
  const projectId = active;
  const [evidence, setEvidence] = useState<ProjectEvidence | null>(null);
  const [error, setError] = useState("");
  const [sources, setSources] = useState<ProjectSources>();
  const [revision, setRevision] = useState(0);
  const [switching, setSwitching] = useState(false);
  const [loading, setLoading] = useState(false);
  const shown = useRef("");
  useEffect(() => {
    if (!projectId) return;
    let current = true;
    // Kept while the same project is read again, so an open list does not close under the reader.
    if (shown.current !== projectId) {
      shown.current = projectId;
      setEvidence(null);
      setSources(undefined);
    }
    setLoading(true);
    setError("");
    const project = `${base}/projects/${encodeURIComponent(projectId)}`;
    Promise.allSettled([load<ProjectEvidence>(project + "/intelligence"), load<ProjectSources>(project)]).then(([result, details]) => {
      if (!current) return;
      if (result.status === "fulfilled") setEvidence(result.value);
      if (details.status === "fulfilled") setSources(details.value);
      const failures = [result, details].filter(item => item.status === "rejected");
      if (failures.length) setError("Some project details could not be loaded. Please retry.");
      setLoading(false);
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
    select(id);
    setEvidence(null);
    setSources(undefined);
    setError("");
  }

  return <section className="project-library stack" aria-labelledby="saved-projects-heading">
    <h2 id="saved-projects-heading">Saved projects</h2>
    {projects.length === 0 ? <p className="muted">Projects onboarded through chat appear here.</p> : <>
      <div className="project-grid" aria-label="Saved project cards">
        {projects.map(project => <article className="project-tile" key={project.id} data-testid={`project-${project.id}`}>
          <h3>{project.name}</h3>
          <div className="row"><button type="button" onClick={() => openChat(project.id)}>Open chat</button>
            <button type="button" className="ghost" aria-pressed={projectId === project.id}
              onClick={() => { if (projectId !== project.id) selectProject(project.id); }}>Details</button></div>
        </article>)}
      </div>
      {!projectId && <p className="muted">Select Details on a project to inspect its saved context.</p>}
      {projectId && <section className="card stack" aria-label="Selected project details">
      <div className="section-row"><h3>{projects.find(project => project.id === projectId)?.name || "Project details"}</h3>
        <button type="button" onClick={() => openChat(projectId)}>Open project chat</button></div>
      {loading && <p role="status">Loading project details…</p>}
      {error && <div className="row" role="alert"><span>{error}</span>
        <button type="button" className="ghost" onClick={() => setRevision(value => value + 1)}>Retry</button></div>}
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
      </section>}
    </>}
  </section>;
}
