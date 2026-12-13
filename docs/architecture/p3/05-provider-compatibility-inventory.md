# Provider compatibility inventory

This is an incremental compatibility inventory, not an all-provider account migration or live validation report.

| Provider | Retained surface | P3 execution boundary |
|---|---|---|
| GitHub | Legacy repository adapter, login and governed engineering operations retained; account read routes and typed agent capability added | Controlled OAuth, multiple accounts, canonical grants, metadata/source/CI/log investigation; legacy index/write-path review pending |
| GitLab.com | Existing account OAuth and account project-list capability | Controlled backend lifecycle and browser-to-Chat journey exercised |
| Jenkins | Existing scoped API-token/project adapter | No adapter change; full compatibility NOT RUN |
| Azure DevOps | Existing scoped project adapter | No adapter change; full compatibility NOT RUN |
| AWS | Existing governed role/resource and worker contracts | No adapter change; full compatibility NOT RUN |
| Azure | Existing governed workload/resource and worker contracts | No adapter change; full compatibility NOT RUN |
| Google Cloud | Existing governed identity/resource and worker contracts | No adapter change; full compatibility NOT RUN |
| Kubernetes | Existing namespace/resource and approved worker contracts | No adapter change; full compatibility NOT RUN |
| Mage | Existing brokered credentials, grants and exact execution governance | Existing broker/durability/freshness/concurrency tests in affected selection; complete native journey pending |
| SSH | Existing host verification and scoped worker restrictions | No adapter change; full compatibility NOT RUN |
| Local Agent | Existing enrollment, source grants and scoped device operations | No adapter change; full compatibility NOT RUN |
| Custom MCP | Existing reviewed/quarantined capability contracts | No adapter change; full compatibility NOT RUN |

Broker persistence-mode restrictions are shared. Production adapters cannot use the local broker as a managed secret backend. The affected tests qualify controlled local behavior only; they do not enable provider credentials, production execution or external writes. No dependency installation or live provider call was performed.
