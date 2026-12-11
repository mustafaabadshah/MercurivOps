# Jenkins Operation Contract (M51)

## Parameter Validation, Config Fingerprinting & Official APIs
- **Official References (`JENKINS_API_CONTRACT_SOURCES`)**: Remote Access API, scripted client Basic auth (`username:api_token`, crumb-exempt), CSRF protection, permissions, build authorization, controller isolation, and Declarative Jenkinsfiles.
- **Folder & Job Path Encoding**: `encode_jenkins_job_path` encodes nested folders into `/job/<seg>/job/<seg>` and rejects `..`, `\`, `?`, `#`.
- **Configuration Fingerprinting**: `LiveJenkinsHttpClient.inspect_job` fetches `/config.xml`, validates via `validate_safe_jenkins_xml` (rejecting `<!DOCTYPE` and `<!ENTITY`), and computes a SHA-256 `config_fingerprint`.
- **Parameter Validation**: `validate_build_parameters` enforces typed schemas (`string`, `boolean`, `choice`, `integer`), rejects unknown/injection/password parameters, and binds exact parameters into `proposal_digest`.
