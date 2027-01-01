"use client";

import { useEffect, useState } from "react";
import { failureMessage, load, put } from "../../lib/workspace-api";

type Found = { possible: boolean; on: boolean };

/** Starts MercurivOps and Docker at the Windows sign-in, so watching, backups and jobs go on. Off until the owner turns it on. */
export function StartWithWindows({ base }: { base: string }) {
  const url = `${base}/start-with-windows`;
  const [found, setFound] = useState<Found | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => { load<Found>(url).then(setFound).catch(() => { /* not the owner, or not this computer */ }); }, [url]);
  if (!found?.possible) return null;
  return <div className="stack" data-testid="start-with-windows">
    <label className="row"><input type="checkbox" checked={found.on} disabled={working} onChange={event => {
      setWorking(true); setError("");
      put<Found>(url, { on: event.target.checked }).then(setFound).catch(failure => setError(failureMessage(failure)))
        .finally(() => setWorking(false));
    }} /> Start with Windows</label>
    <p className="section-desc">Starts MercurivOps and Docker when you sign in to Windows. Without it nothing watches your apps, makes
      backups or works by itself until you start MercurivOps.</p>
    {error && <p role="alert">{error}</p>}
  </div>;
}
