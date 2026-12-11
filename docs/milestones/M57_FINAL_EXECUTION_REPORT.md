# M57 execution report

**M57_PARTIAL_AWS_ENGINEERING**

## M56 residual corrections

- Operation replay now checks workspace and project scope for Jenkins, GitLab, Azure Pipelines, container, installation, SSH, IaC and Ansible receipts. Reconciliation also checks the proposal project. [Control plane](../../foundation/app.py)
- The v3.1 credential resolver selects a project-compatible connection and active grant. GitLab and Azure webhook authentication requires configured credentials and durable provider delivery IDs. [Control plane](../../foundation/app.py) · [Delivery records](../../foundation/store.py)
- Production tool proposals obtain release metadata through a configured server resolver. The proposal distinguishes a known release digest from a hash verified against actual artifact bytes and rejects stale or mismatched metadata. Production artifact execution still requires scoped worker dispatch. [Tool provenance](../../foundation/v3/tool_installation.py)
- Container changes, IaC apply and Local Agent SSH routes require an actual scoped dispatch path or the controlled harness. Enrolling a device alone supplies no backend host execution authority. The real remote IaC and Ansible worker workflow remains open.

## AWS workflow

The project workspace supports saving a role, generating a connection-specific external ID, verifying the assumed account and role, and granting an exact VPC, subnet, or EC2 instance read. AWS role verification checks that both a missing external ID and an unrelated external ID are denied. Each read uses a short-lived regional session scoped to one EC2 Describe action, checks caller identity, and validates the returned account and resource ID. The connector gateway rechecks authorization before returning the audited result.

The AWS adapter accepts an explicitly configured platform STS client. The customer operation session uses explicit temporary credentials and a regional endpoint. The controlled fixture exercises the actual MercurivOps API, Deep Agents tool discovery and invocation, and the workspace UI. The Python environment has no installed Boto3 or Botocore. AWS provider traffic and the SDK contract against installed Botocore remain unverified. [AWS adapter](../../foundation/v3/aws_engineering.py) · [AWS AssumeRole contract](https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRole.html) · [AWS third-party role trust](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_common-scenarios_third-party.html)

In an authorized account, the customer role trust should name the platform principal, allow `sts:AssumeRole` and require an exact `sts:ExternalId` match. MercurivOps applies a separate grant for the exact resource ARN, connection, workspace, project and owner before invoking the corresponding read. The adapter takes a platform STS client through the application factory. The default application leaves role verification unavailable until that adapter is explicitly supplied.

| Operation | Provider action | Resource evidence |
| --- | --- | --- |
| `aws.ec2.vpc.inspect` | `ec2:DescribeVpcs` | VPC state and primary IPv4 CIDR |
| `aws.ec2.subnet.inspect` | `ec2:DescribeSubnets` | Subnet state, VPC ID, IPv4 CIDR when present and public IPv4 assignment setting |
| `aws.ec2.instance.inspect` | `ec2:DescribeInstances` | Instance state and type, linked VPC and subnet when present, and whether AWS reports a public IPv4 address |

Each result includes account, region, management ownership status and an operation ID for the permission audit. Instance evidence omits the IP address itself and provider tags. The existing VPC request paths and response fields remain compatible. [DescribeVpcs](https://docs.aws.amazon.com/boto3/latest/reference/services/ec2/client/describe_vpcs.html) · [DescribeSubnets](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeSubnets.html) · [DescribeInstances](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeInstances.html)

Chat discovery requires one verified AWS connection owned by the current user in the project. The workspace panel supports explicit selection when the user has multiple connections. Discovery offers an operation only while the connection has an active grant for that resource kind. The API checks the exact grant on every read.

## Evidence boundaries

The AWS browser scenario drives the workspace against loopback FastAPI and controlled STS and EC2 responses. The backend tests assert each read result, cross-project and wrong-provider-account denial, missing-grant denial, revocation, operation-specific STS permissions, response redaction, and actual Deep Agents invocation.

The first full regression exposed 13 historical tests whose synthetic repository URL was hitting GitHub, an AWS-era connector catalog ordering assumption, and a webhook origin handling regression. The final run uses an explicit fixture only for the affected historical tests, selects the GitHub catalog entry by ID, and validates webhook authentication without a browser Origin header. Both regression runs used disposable source copies to preserve historical evaluation files. [Regression evidence](../../artifacts/m57/regression_results.json)

| Check | Result | Duration |
| --- | --- | --- |
| Initial M57 backend regression | 206 passed, 1 PostgreSQL integration test skipped | 316.64 s |
| Initial M57 Edge regression against loopback backend and controlled providers | 24 passed | 3.8 min |
| Initial M57 Edge regression with mocked API responses | 4 passed | 10.6 s |
| Inventory continuation focused backend suite | 28 passed, 1 PostgreSQL integration test skipped | 33.98 s |
| Inventory continuation full backend regression | 208 passed, 1 PostgreSQL integration test skipped | 440.67 s |
| Inventory continuation Edge scenario against loopback backend | 1 passed | 9.3 s |
| Inventory continuation Edge regression against loopback backend and controlled providers | 24 passed | 4.2 min |
| Inventory continuation Edge regression with mocked API responses | 4 passed | 21.5 s |
| Ruff, dependency consistency, legacy syntax, TypeScript and Next.js production build | Passed | |

## Remaining M57 gates

Managed resource ownership remains unknown. Broader cloud resource intelligence, pricing and budget decisions, exact native mutation approval, worker dispatch, independent mutation verification, reconciliation, and live validation remain open. M58 remains gated.

Architecture review remains pending for shared cloud mutation ownership and the M58 provider contract. Security review remains pending for production worker isolation and deployment of the platform STS identity.

M58 remains blocked until MercurivOps can establish cloud resource ownership, bind cost and exact mutations to approval, dispatch through a scoped worker, and independently reconcile the provider state. Azure DevOps pipeline coverage remains separate from the future Azure Cloud connector. The controlled AWS read adds no live internship or commercial release credit. Model and context efficiency for M57 remains unmeasured.

For the first native EC2 operation, the ownership decision needs authoritative evidence bound to the workspace, project, exact ARN and infrastructure-state revision. An approval needs to bind the operation and target, the observed precondition, and a bounded cost decision. The worker needs to recheck those values and the current grant immediately before dispatch. A separate read needs to establish the intended postcondition, with an unresolved receipt if provider state remains ambiguous. These requirements remain open for architecture and security review.

[Architecture v3.1 ADRs](../architecture/ARCHITECTURE_V3_1_ADRS.md) · [Short-lived cloud credentials](../architecture/adr/ADR-014-short-lived-federated-cloud-credentials.md) · [Independent verification](../architecture/adr/ADR-018-independent-evidence-based-verification.md)

[Evidence and outstanding gates](../../artifacts/m57/final_execution_summary.json) · [External blockers](../../artifacts/m57/external_blockers.json) · [Earlier M56 evidence](../../artifacts/m56/final_execution_summary.json)
