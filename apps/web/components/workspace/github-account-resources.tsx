"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Installation = { installation_id: number; account: string };
type Repository = { installation_id: number; repository_id: number; full_name: string; default_branch: string };
type Selected = { installation_id: number; repository_id: number; grant_id: string };

export function GitHubAccountResources({ base, connectionId }: { base: string; connectionId: string }) {
  const root = `${base}/connections/v31/${encodeURIComponent(connectionId)}`;
  const [installations, setInstallations] = useState<Installation[]>([]);
  const [selected, setSelected] = useState<Selected[]>([]);
  const [repositories, setRepositories] = useState<Repository[]>([]);
  const [installation, setInstallation] = useState("");
  const [nextPage, setNextPage] = useState<number | null>(null);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    setBusy(true);
    setError("");
    setInstallations([]);
    setSelected([]);
    setRepositories([]);
    setInstallation("");
    setNextPage(null);
    Promise.all([
      load<{ installations: Installation[]; truncated: boolean }>(root + "/github/installations", controller.signal),
      load<{ repositories: Selected[] }>(root + "/github/repositories/selected", controller.signal),
    ]).then(([available, grants]) => {
      if (controller.signal.aborted) return;
      setInstallations(available.installations);
      setSelected(grants.repositories);
      if (available.truncated) setError("Only the first installations were returned. Ask your administrator to narrow access.");
    }).catch(failure => { if (!controller.signal.aborted) setError(failureMessage(failure)); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [root]);

  async function list(id: string, page = 1) {
    setBusy(true);
    setError("");
    if (page === 1) { setRepositories([]); setNextPage(null); }
    setInstallation(id);
    try {
      if (!id) return;
      const result = await load<{ repositories: Repository[]; next_page: number | null }>(
        `${root}/github/installations/${encodeURIComponent(id)}/repositories?page=${page}`);
      setRepositories(previous => page === 1 ? result.repositories : [...previous, ...result.repositories]);
      setNextPage(result.next_page);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  async function change(repository: Repository, grant?: Selected) {
    setBusy(true);
    setError("");
    try {
      if (grant) await post(`${root}/shares/${encodeURIComponent(grant.grant_id)}/revoke`);
      else await post(root + "/github/repositories/select", {
        installation_id: repository.installation_id, repository_id: repository.repository_id,
      });
      const result = await load<{ repositories: Selected[] }>(root + "/github/repositories/selected");
      setSelected(result.repositories);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  return <section className="stack" aria-label="GitHub repository access" aria-busy={busy}>
    <h3>Repository access</h3>
    <p className="muted">Choose repositories for read access. Connecting your account does not grant repository access.</p>
    {error && <p role="alert">{error}</p>}
    <label>GitHub account or organization
      <select value={installation} disabled={busy} onChange={event => void list(event.target.value)}>
        <option value="">Choose an installation</option>
        {installations.map(item => <option key={item.installation_id} value={item.installation_id}>{item.account}</option>)}
      </select>
    </label>
    {!busy && !error && installations.length === 0 && <p>No eligible read-only installations found. Ask your administrator to review the GitHub App installation and permissions.</p>}
    {busy && <p role="status">Checking repository access…</p>}
    {!busy && installation && repositories.length === 0 && !error && <p>No accessible repositories returned.</p>}
    <ul className="stack">{repositories.map(repository => {
      const grant = selected.find(item => item.installation_id === repository.installation_id && item.repository_id === repository.repository_id);
      return <li key={repository.repository_id} className="section-row">
        <span>{repository.full_name} {grant && <small className="muted">Read granted</small>}</span>
        <button disabled={busy} onClick={() => void change(repository, grant)}>{grant ? "Remove read access" : "Allow read access"}</button>
      </li>;
    })}</ul>
    {nextPage && <button className="ghost" disabled={busy} onClick={() => void list(installation, nextPage)}>Load more repositories</button>}
  </section>;
}
