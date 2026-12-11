# Connector execution gateway · M40.3

The server-owned [connector registry](../../foundation/v3/connector_contract.py) validates operation input, output and response size. The read entry point dispatches R0 operations that require no approval and make no external mutation.

| Adapter | Authority and evidence |
| --- | --- |
| GitHub inventory | Workspace membership and repository ownership, scoped GitHub App grant, workspace control, read policy, connector revision and indexed commit. Audit records the observed commit and file count |
| Stored knowledge | Workspace membership, workspace control, current search connection, and read policy. Search returns scoped local evidence and records a match count |
| Local Agent inventory and recorded snapshots | Workspace membership, enrollment, workspace control, and device-read policy. Snapshot reads require a current directory grant and record the operation ID |

The API binds the target and resolves authorization before invoking a registry handler. The [gateway](../../foundation/v3/connector_gateway.py) checks read policy, permission, response size, credential patterns, and deadlines. The API rechecks authorization before returning evidence. Deep Agents discovers and invokes the workspace's offered GitHub and Knowledge capabilities. The Local Agent patch below is the first verified shared mutation path.

Local Agent dispatch claims a queued operation with a conditional update. Safe mode holds queued mutations, and dispatch blocks operations whose grants are unavailable. Identical results are acknowledged. A conflicting result cannot overwrite the first result.

## M40.5 Local Agent patch

The existing device operations route accepts a typed `apply_patch` proposal and returns its pending operation and digest. An owner session submits that digest to the operation's `/approve` route. Approval and the transition to queued share one transaction. The heartbeat channel revalidates eligibility before claiming the row.

The Local Agent restores a disposable copy under its original grant and journals the expected effects before writing. Success requires a read-back of execution copy and original targeted file hashes. Expired dispatches request evidence recovery via heartbeat. Recovery reads the existing journal and disk and never applies another patch. An in-flight patch can return evidence after revocation using the existing unexpired device credential.
