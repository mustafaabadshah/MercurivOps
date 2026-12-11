# MCP threat model

| Risk | Current control |
| --- | --- |
| Arbitrary executable or arguments | The reviewed adapter uses the current Python executable, isolated Python mode and the exact reviewed server script. The adapter checks the source hash and launches a verified copy in a temporary directory. |
| Prompt injection or schema substitution | Server descriptions and annotations grant no rights. Server identity and exact input and output schemas are checked before invocation. Only the typed manifest evidence is released. |
| Project or workspace evidence disclosure | Shared project connector checks run before dispatch and after the result. Saved receipts also check the current conversation owner, connector instance and indexed source. |
| Credential access | The local stdio SDK inherits its limited environment. The host supplies no account or provider tokens. The HTTP test uses a synthetic token scoped to the fixed loopback fixture. |
| Redirects, private hosts and DNS rebinding | The executable product transport is local stdio. The HTTP fixture pins its exact URL, disables environment proxies and redirects, and binds loopback. General remote authorization and destination safety remain unverified. |
| Uncertain external effects | The MCP catalogue exposes a read-only operation. The shared Local Agent mutation workflow retains its existing approval and reconciliation. |
| Process and resource exhaustion | The adapter limits concurrent stdio calls and protocol time. It restricts the reviewed catalogue, result size and manifest size. The trusted server and SDK transport still require production isolation for arbitrary third-party executable or output sources. |

The current boundary is a controlled first-party subprocess. OS isolation and production network policy remain separate validation requirements. Existing saved conversation prose follows conversation access rules. The typed MCP receipt separately rechecks the current connector grant and snapshot. [MCP security guidance](https://modelcontextprotocol.io/docs/2025-11-25/tutorials/security/security_best_practices)
