# SSH Security & Host Trust (M55)

- **Strict Host-Key Verification (`verify_pinned_host_key`):** Unknown or changed host keys are rejected; `LiveOpenSSHAdapter` uses `-F NUL`/`/dev/null`, `-o StrictHostKeyChecking=yes`, `-o UserKnownHostsFile=<pinned>`, `-o BatchMode=yes`, `-o ForwardAgent=no`, `-o ForwardX11=no`, `-o PermitLocalCommand=no`, `-o ClearAllForwardings=yes`.
- **Direct vs Private Route Isolation (`validate_ssh_destination`):** Direct backend connections block `localhost`, `127.0.0.1`, RFC1918 private IPs, and link-local/metadata IPs (`169.254.169.254`). Private infrastructure requires `route="LOCAL_AGENT"` bound to an active enrolled `EnrolledDevice`.
- **Remote Path & Command Safety:** `validate_remote_path` blocks `..`, null bytes, `/.ssh/`, `/etc/shadow`, `/etc/sudoers`, and paths escaping `authorized_root`. `build_typed_remote_command` rejects shell metacharacters and arbitrary shell strings.
- **Output Redaction (`redact_ssh_output`):** Scrubs `-----BEGIN ... PRIVATE KEY-----` blocks and `SSH_PASSPHRASE=`/`Authorization:` tokens before returning output.
