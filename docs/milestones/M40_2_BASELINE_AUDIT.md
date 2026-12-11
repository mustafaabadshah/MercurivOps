# M40.2 baseline audit

The Windows workspace is `E:\MM Office\MercurivOps`. Git is on `master` with no HEAD commit. Source, tests and prior artifacts appear as untracked content, so Git diff cannot establish historical preservation. The existing agent environment passed pip check. The prior M40 report records 103 passing backend tests, one skipped PostgreSQL test and two passing browser fixture tests.

The active app uses Next.js and FastAPI. The standalone prototype remains separate. The [route inventory](../../artifacts/m40_2/api_authorization_matrix.json) lists 95 canonical operations and versioned aliases alongside declared dependencies and direct policy calls. These observations are an inventory rather than authorization proof.

Baseline defects included unenforced SDK token scopes, remote-only Local Agent directory grants, misleading cloud rollback status, checkpoint path divergence from the effective database, and project chats sharing workspace history.

Local validation used disposable databases. Live GitHub writes, real model calls, deployments and external infrastructure validation remain open.
