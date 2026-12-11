# Jenkins Connector Architecture (M51)

## Reuse of Existing M40 Universal Connector SDK
M51 extends the universal connector architecture (`ConnectorRegistry`, `OperationContract`, `policy.evaluate`) without creating a competing approval or gateway system:
- **Connector Registry (`foundation/v3/jenkins_connector.py`)**: Registers `CONNECTOR_ID = "jenkins"`, `VERSION = "1.0.0"` with 15 typed `OperationContract` operations.
- **Production HTTP Adapter (`foundation/v3/jenkins_engineering.py`)**: `LiveJenkinsHttpClient` communicates over `httpx.Client` using Jenkins Remote Access API with Basic auth (`username:api_token`), bounded response sizes, and `follow_redirects=False`.
- **Controlled Stateful HTTP Harness (`StatefulJenkinsHttpHarness`)**: Implements `httpx.BaseTransport` so `LiveJenkinsHttpClient` exercises real HTTP request serialization, path encoding, auth headers, and response parsing. Production defaults fail closed when unconfigured (`HTTPException(409)`), never falling back to a harness.
- **Persistence (`foundation/store.py`)**: `JenkinsConnectionRecord`, `JenkinsProposalRecord`, `JenkinsOperationRecord`.
