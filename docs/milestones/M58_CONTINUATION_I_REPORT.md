# M58 governed Azure deallocation

## Governance and scope

M58 adds deallocation of one reviewed, existing non-production Azure VM. Azure reservations use the public cloud, Entra tenant, subscription and normalized ARM VM path. AWS ARN keys retain their existing form. Azure native operations and supported IaC plans use the same reservation table. The IaC resolver must return reviewed targets for the saved plan and state revision. External Terraform and OpenTofu processes operate outside that reservation boundary.

The operator provisions separate exact registration and deallocation grants. An authenticated owner registers the VM against an independent ARM observation and current reviewed ownership. The approval digest binds the target, current connection and grant revisions, Entra identity, ownership, workspace policy, observed size and power state, expected postcondition, deadline and M47 cost inputs. The operator supplies reviewed price evidence and an incremental exposure bound. Authorization does not change provider billing. Existing storage and networking charges can continue. [Azure VM states and billing](https://learn.microsoft.com/en-us/azure/virtual-machines/states-billing)

## Execution and recovery

`services.cloud_worker` accepts `--provider azure` and an explicit operator module exposing `build_azure_authority()`. It uses the existing durable connector queue and polling lifecycle. An atomic claim and canonical reservation precede provider dispatch. The operation record holds the reviewed polling reference, provider acceptance and request ID when available, next eligible observation time, and stopping conditions. The worker validates the poll origin, subscription, region and resource group when supplied, and attaches fresh credentials per read. An independent VM Instance View must observe `deallocated` before verification is recorded. Lost responses and expired dispatch leases move into observation without resending the POST. External-effect uncertainty retains its reservation until independent verification. [ARM asynchronous operations](https://learn.microsoft.com/en-us/azure/azure-resource-manager/management/async-operations) · [VM deallocation contract](https://learn.microsoft.com/en-us/rest/api/compute/virtual-machines/deallocate?view=rest-compute-2025-04-01)

## Product integration

Deep Agents can prepare and retrieve an Azure deallocation in the selected project conversation. Chat has an explicit connection selector, and recognized conversations retain that selection on reload. Connections exposes management registration only when the exact registration grant is present. The shared Chat and Executions card displays the proposed state change, cost bound, trusted approval control, ARM status and independent VM evidence. Azure DevOps and the AWS worker use their existing paths.

## Local acceptance

`M58_GOVERNED_AZURE_CLOUD_ENGINEERING_LOCAL_VERIFIED_EXTERNAL_GATES_OPEN`

The full backend regression recorded 226 passes and one PostgreSQL skip in 419.84 seconds. The production build passed, followed by four mocked workspace tests in 9.4 seconds and 25 FastAPI browser integration tests in 3.2 minutes. Each browser suite used one Edge worker. The integration run logged a Windows socket reset outside test assertions and exited successfully. Free physical memory at the start of each heavy stage was 1.15–1.56 GiB. [Verification evidence](../../artifacts/m58-continuation-i/final_execution_summary.json)

## External boundaries

The provider and worker tests use controlled ARM, pricing and Entra responses. Live Azure operations, production workload identity, deployed worker isolation, live Azure billing evidence, PostgreSQL, hosted-model tests and prior external provider validation remain open. Deployment architecture and security reviews are still required for the operator-owned review sources and production identity. DeepSeek key rotation remains unconfirmed. [Prior M58 evidence](../../artifacts/m58/final_execution_summary.json) · [Continuation evidence](../../artifacts/m58-continuation-i/final_execution_summary.json)

## M59 handoff

`M59_LOCAL_IMPLEMENTATION_READY_EXTERNAL_GATES_OPEN`

Reuse the shared ownership, grant, cost, approval, reservation and connector operation records. Define the Google Cloud resource identity against the provider's canonical hierarchy and use it consistently across native and reviewed IaC targets. Extend the existing worker with scoped provider dispatch and persist the provider's operation reference before resuming with read-only polling. Verify the desired resource state through a separately authorized read, including after expiration or a lost response. Keep external identity, regional isolation and live-provider evidence as distinct gates.
