"use client";

import { type FormEvent, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type Connection = {
  connection_id: string; display_name: string; provider_id: string; project_id: string; status: string;
  aws_role?: { region: string; external_id: string };
};
type ResourceKind = "vpc" | "subnet" | "instance";
const resourceLabels: Record<ResourceKind, string> = { vpc: "VPC", subnet: "subnet", instance: "EC2 instance" };
const vpcActions = { grant: "vpc-grants", inspect: "vpc-inspection", revoke: "vpc-grants/revoke" };
type Receipt = { operation_id: string; evidence: {
  vpc_id?: string; subnet_id?: string; instance_id?: string; state: string; ipv4_cidr?: string | null;
  account_id: string; region: string; management_ownership: string; instance_type?: string;
  auto_assign_public_ipv4?: boolean | null; public_ipv4_assigned?: boolean;
} };

export function AwsPanel({ base, projectId }: { base: string; projectId: string }) {
  const [connections, setConnections] = useState<Connection[]>([]);
  const [selected, setSelected] = useState("");
  const [kind, setKind] = useState<ResourceKind>("vpc");
  const [resourceId, setResourceId] = useState("");
  const [receipt, setReceipt] = useState<Receipt>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const endpoint = base + "/projects/" + encodeURIComponent(projectId) + "/aws/connections";
  const connection = connections.find(item => item.connection_id === selected);
  const label = resourceLabels[kind];

  async function refresh() {
    const result = await load<{ connections: Connection[] }>(base + "/connections/v31");
    setConnections(result.connections.filter(item => item.provider_id === "aws" && item.project_id === projectId));
  }

  async function perform(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    setReceipt(undefined);
    try { await action(); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(event.currentTarget));
    void perform(async () => {
      const saved = await post<Connection>(endpoint, fields);
      await refresh();
      setSelected(saved.connection_id);
    });
  }

  function resourceAction(action: keyof typeof vpcActions) {
    void perform(async () => {
      const route = kind === "vpc" ? vpcActions[action] : "resources/" + kind + "/" + action;
      const url = endpoint + "/" + selected + "/" + route;
      const id = resourceId.trim();
      const body = kind === "vpc" ? { vpc_id: id } : { resource_id: id };
      if (action === "inspect") {
        setReceipt(await post<Receipt>(url, body));
      } else {
        await post(url, body);
        const title = label[0].toUpperCase() + label.slice(1);
        setNotice(action === "grant" ? title + " read granted." : title + " read grant revoked.");
      }
    });
  }

  return <details className="mv-card stack" onToggle={event => {
    if (event.currentTarget.open) void perform(refresh);
  }}>
    <summary>AWS role and resource inspection</summary>
    <form className="row" onSubmit={create}>
      <label>Connection name <input name="display_name" minLength={2} maxLength={80} required /></label>
      <label>AWS account ID <input name="account_id" pattern="[0-9]{12}" required /></label>
      <label>IAM role ARN <input name="role_arn" required /></label>
      <label>AWS region <input name="region" placeholder="us-east-1" required /></label>
      <button disabled={busy}>Save AWS role</button>
    </form>
    {connections.length > 0 && <label>AWS connection
      <select disabled={busy} value={selected} onChange={event => { setSelected(event.target.value); setReceipt(undefined); }}>
        <option value="">Select an AWS connection</option>
        {connections.map(item => <option key={item.connection_id} value={item.connection_id}>{item.display_name}</option>)}
      </select>
    </label>}
    {connection?.aws_role && <div className="stack">
      <p>{connection.status.replaceAll("_", " ").toLowerCase()} · {connection.aws_role.region}</p>
      {connection.status !== "REVOKED" && <>
        <p>Configure role trust for your platform STS identity with this external ID.</p>
        <code>{connection.aws_role.external_id}</code>
        <div className="row">
          <button disabled={busy} onClick={() => void perform(async () => {
            await post(endpoint + "/" + selected + "/verify");
            await refresh();
          })}>Verify AWS role</button>
          <button disabled={busy} onClick={() => void perform(async () => {
            await post(base + "/connections/v31/" + selected + "/revoke");
            await refresh();
          })}>Revoke AWS connection</button>
        </div>
        {connection.status === "CONNECTED" && <div className="row">
          <label>Resource type <select disabled={busy} value={kind} onChange={event => {
            setKind(event.target.value as ResourceKind);
            setResourceId("");
            setReceipt(undefined);
            setNotice("");
            setError("");
          }}>
            <option value="vpc">VPC</option>
            <option value="subnet">Subnet</option>
            <option value="instance">EC2 instance</option>
          </select></label>
          <label>{label} ID <input disabled={busy} value={resourceId}
            onChange={event => { setResourceId(event.target.value); setReceipt(undefined); }} /></label>
          <button disabled={busy || !resourceId.trim()} onClick={() => resourceAction("grant")}>Grant {label} read</button>
          <button disabled={busy || !resourceId.trim()} onClick={() => resourceAction("inspect")}>Inspect {label}</button>
          <button disabled={busy || !resourceId.trim()} onClick={() => resourceAction("revoke")}>Revoke {label} grant</button>
        </div>}
      </>}
    </div>}
    {receipt && <dl>
      <dt>Resource</dt><dd>{receipt.evidence.instance_id ?? receipt.evidence.subnet_id ?? receipt.evidence.vpc_id} · {receipt.evidence.state}</dd>
      <dt>Scope</dt><dd>{receipt.evidence.account_id} · {receipt.evidence.region}</dd>
      {receipt.evidence.ipv4_cidr && <><dt>IPv4 CIDR</dt><dd>{receipt.evidence.ipv4_cidr}</dd></>}
      {receipt.evidence.instance_type && <><dt>Instance type</dt><dd>{receipt.evidence.instance_type}</dd></>}
      {typeof receipt.evidence.auto_assign_public_ipv4 === "boolean" && <>
        <dt>Auto-assign public IPv4</dt><dd>{receipt.evidence.auto_assign_public_ipv4 ? "Enabled" : "Disabled"}</dd>
      </>}
      {typeof receipt.evidence.public_ipv4_assigned === "boolean" && <>
        <dt>Public IPv4 assigned</dt><dd>{receipt.evidence.public_ipv4_assigned ? "Yes" : "No"}</dd>
      </>}
      <dt>Management ownership</dt><dd>{receipt.evidence.management_ownership.toLowerCase()}</dd>
      <dt>Operation</dt><dd><code>{receipt.operation_id}</code></dd>
    </dl>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
