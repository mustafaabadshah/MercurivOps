# M58 governed Azure engineering

**Verdict** · `M58_AZURE_READ_INTELLIGENCE_VERIFIED_MUTATION_PENDING`

**M59** · `M59_ENTRY_BLOCKED_BY_M58_LOCAL_DEFECT`

## Azure Cloud

Azure Cloud uses separate connection and capability identifiers from Azure DevOps. Owners save a project-scoped Azure public cloud connection with an Entra tenant, application client ID and subscription. The server injects an operator-provisioned workload assertion by connection and identity. Verification exchanges that assertion with Entra and checks the returned ARM subscription and tenant. The default server has no workload assertion source. Connection creation stores identifiers only. [Entra workload identity federation](https://learn.microsoft.com/en-us/entra/workload-id/workload-identity-federation) · [Client credentials exchange](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow) · [ARM subscription contract](https://learn.microsoft.com/rest/api/resources/subscriptions/get?view=rest-resources-2022-12-01)

Connections and Deep Agents use the existing `ConnectorGateway` with current exact project grants for VM, virtual network and subnet reads. Revoking a grant or connection blocks further inspection. Deep Agents discovers the Azure connection when exactly one verified connection is available in the project. ARM read evidence is bounded to fields such as address ranges, VM size and independently read power state. [VM model](https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/get?view=rest-compute-2025-04-01) · [VM instance view](https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/instance-view?view=rest-compute-2025-04-01) · [Virtual network](https://learn.microsoft.com/en-us/rest/api/virtualnetwork/virtual-networks/get?view=rest-virtualnetwork-2026-03-01) · [Subnet](https://learn.microsoft.com/en-us/rest/api/virtualnetwork/subnets/get?view=rest-virtualnetwork-2026-03-01)

## Deallocation boundary

The narrow ARM adapter can submit one exact VM deallocation, validate a provider polling reference, honor the polling schedule and resume a serialized checkpoint with reads. HTTP acceptance, terminal ARM status and independently observed VM deallocation are distinct. A missing or out-of-scope poll URL never receives credentials. A separate power-state read establishes observed state. This transport has no exposed deallocation capability, API route or frontend control.

The selected implementation uses typed ARM REST over the existing HTTPX dependency. Tests exercise actual requests through an injected controlled transport. This milestone uses no Azure SDK or live workload identity. The reviewed poll URL family is limited to the same subscription, public ARM origin and Compute operation paths. Unrecognized references require independent inspection and reconciliation. Azure operation polling can require resource-group access beyond a resource-level grant. [ARM asynchronous operations](https://learn.microsoft.com/en-us/azure/azure-resource-manager/management/async-operations) · [VM deallocate](https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/deallocate?view=rest-compute-2025-04-01)

## Open gates

Azure ownership registration, shared IaC reservations, reviewed pricing, exact approval, the shared durable worker and database persistence of the ARM checkpoint remain open. Production security review remains pending for workload identity and ARM polling authorization. Architecture review remains pending for adapting cloud ownership and asynchronous receipts across providers. External AWS and Azure validation, PostgreSQL and the earlier commercial gates remain separate. Mage ADR-026 remains in its existing advisory scope. [M57 acceptance](../../artifacts/m57-final-acceptance/final-regression/acceptance.json) · [M58 evidence](../../artifacts/m58/final_execution_summary.json)
