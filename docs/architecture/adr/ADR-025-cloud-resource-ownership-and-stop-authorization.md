# ADR-025 · Cloud resource ownership and stop authorization

**Status** · Implemented for the controlled EC2 fixture. Production coordination and security review remain open.

The connection owner, the provider's account owner and the system that manages a cloud resource can differ. A read receipt establishes observed provider identity and state. Management authority requires a separate decision bound to the workspace, project, connection, account, region, canonical resource, evidence source and revision. A missing, expired or conflicting decision leaves the resource ineligible for native mutation. An IaC or externally managed decision also denies native mutation.

The controlled worker accepts only an explicitly injected authority and an exact stop grant. The canonical proposal binds the approved stop to the current connection, grant, ownership decision, cost evidence, policy and observed instance type and state. The owner approves the proposal digest through the API. The default app has no controlled authority or production stop adapter.

Dispatch records intent in the existing connector operation table before invoking the fixture provider. The operation is unique per workspace, canonical resource and ownership revision. Restart recovery reads provider state without dispatching again. A lost response and an independently observed stopped state remain distinguishable from an accepted request followed by an observed stopped state.

Production needs a shared reservation boundary for native and IaC operations, rooted in authoritative infrastructure-state identity and revision. The controlled workflow does not coordinate with external IaC tools. The worker entry point supports the isolated fixture harness, while production queue transport, worker isolation, credential scope and cost coverage require review before enabling real dispatch.

[Version-bound approvals](ADR-012-version-bound-approvals.md) · [Short-lived cloud credentials](ADR-014-short-lived-federated-cloud-credentials.md) · [Independent verification](ADR-018-independent-evidence-based-verification.md) · [AWS stop behavior](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_StopInstances.html)
