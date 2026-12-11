# Jenkins Security Model (M51)

## SSRF, TLS, XML & Secret Protections
- `validate_jenkins_controller_url`: enforces `https://` in production (rejecting `http://` unless `allow_insecure_test_transport=True`), rejects embedded `username:password@` in URLs, rejects cloud metadata (`169.254.169.254`, `metadata.google.internal`), rejects link-local/multicast/loopback/private IPs without an enrolled trusted transport boundary, rejects `..` path traversal, and disables HTTP redirects (`follow_redirects=False`).
- `validate_safe_jenkins_xml`: rejects `<!DOCTYPE` and `<!ENTITY` (XXE) and oversized XML (`> 256,000` bytes).
- Credential confidentiality: API tokens are passed via Basic auth headers in memory and never returned in API responses, receipts, or model context.
