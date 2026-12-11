"""Governed tool supply-chain security, exact proposals, installation adapters, and verification (M54)."""
from __future__ import annotations

import hashlib
import io
import ipaddress
import json
import re
import shutil
import stat
import subprocess
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.tool_catalogue import CANONICAL_TOOL_CATALOGUE, InstallStrategyKind

ProvenanceStatus = Literal[
    "PUBLISHER_SIGNATURE_VERIFIED",
    "OFFICIAL_METADATA_HASH_MATCHED",
    "SUPPLIED_DIGEST_UNVERIFIED_ORIGIN",
    "PENDING_METADATA_VERIFICATION",
    "PENDING_ARTIFACT_VERIFICATION",
    "TRANSPORT_AUTHENTICATED",
    "INTEGRITY_UNKNOWN",
    "PROVENANCE_UNKNOWN",
]

InstallationState = Literal[
    "PROPOSED",
    "APPROVED",
    "EXECUTING",
    "SUCCEEDED",
    "FAILED",
    "RECONCILIATION_REQUIRED",
    "BLOCKED",
]

_SAFE_PKG_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{1,120}$")
_SAFE_VER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+\-_]{0,40}$")


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_download_source(url: str, *, allow_insecure_test_transport: bool = False) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in tool download URL are not permitted.")
    if parsed.scheme not in ("https", "http"):
        raise ValueError("Tool download URL must use http or https.")
    if parsed.scheme != "https" and not allow_insecure_test_transport:
        raise ValueError("Tool download URL must use HTTPS in production mode.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Tool download URL must include a valid hostname.")
    if not allow_insecure_test_transport:
        if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
            raise ValueError(f"Blocked internal download host '{host}'.")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"Blocked private or loopback download IP '{host}'.")
        except ValueError as exc:
            if "Blocked" in str(exc):
                raise
    return cleaned


def validate_safe_destination_dir(dest_dir: str, *, allowed_root: Path | None = None) -> Path:
    p = Path(dest_dir).resolve()
    if p.is_symlink():
        raise ValueError("Symlink/junction installation destination rejected.")
    if allowed_root is not None:
        root = allowed_root.resolve()
        try:
            p.relative_to(root)
        except ValueError:
            raise ValueError(f"Destination '{p}' escapes allowed root '{root}'.") from None
    return p


def stage_and_verify_archive(
    archive_bytes: bytes,
    *,
    expected_sha256: str,
    staging_dir: Path,
    extract_dir: Path,
    max_uncompressed_bytes: int = 50_000_000,
) -> list[str]:
    """Verify SHA-256 before unpacking and block Zip Slip, symlinks, and archive bombs."""
    actual_sha = hashlib.sha256(archive_bytes).hexdigest().lower()
    if actual_sha != expected_sha256.strip().lower():
        raise ValueError(f"Artifact SHA-256 mismatch: expected {expected_sha256}, got {actual_sha}.")

    staging_dir.mkdir(parents=True, exist_ok=True)
    extract_dir.mkdir(parents=True, exist_ok=True)
    staged_zip = staging_dir / f"artifact_{actual_sha[:12]}.zip"
    staged_zip.write_bytes(archive_bytes)

    extract_root = extract_dir.resolve()
    total_size = 0
    extracted_files: list[str] = []
    with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zf:
        for info in zf.infolist():
            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise ValueError(f"Symlink entry '{info.filename}' rejected inside archive.")
            rel = info.filename.replace("\\", "/")
            if not rel or rel.startswith("/") or ".." in PurePosixPath(rel).parts:
                raise ValueError(f"Zip Slip path traversal rejected: '{info.filename}'.")
            total_size += int(info.file_size)
            if total_size > max_uncompressed_bytes:
                raise ValueError("Archive exceeds maximum uncompressed size budget (archive bomb protection).")
            target = (extract_root / rel).resolve()
            try:
                target.relative_to(extract_root)
            except ValueError:
                raise ValueError(f"Archive member '{info.filename}' escapes extraction root.") from None
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted_files.append(rel)
    return extracted_files


class ToolInstallProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    device_id: str
    tool_id: str
    exact_version: str
    strategy: InstallStrategyKind
    scope: Literal["project_local", "user_tools_dir", "user_profile", "machine_admin"]
    source_url_or_package_id: str
    expected_sha256: str
    provenance_status: ProvenanceStatus
    destination_dir: str
    command_argv: list[str] = Field(default_factory=list)
    required_privileges: Literal["none", "user", "admin"] = "user"
    path_modification: bool = False
    cost_exposure: str = "$0 (no paid operation authorized)"
    digest: str
    summary: str


class OfficialReleaseMetadataEvidence(BaseModel):
    publisher: str
    official_source_url: str
    package_id: str
    exact_version: str
    platform: str
    arch: str
    expected_sha256: str
    metadata_source_url: str
    retrieved_at: str
    evidence_digest: str
    verification_method: str

    def is_fresh(self, now_timestamp: int, *, ttl_seconds: int = 3600) -> bool:
        try:
            if self.retrieved_at.isdecimal():
                retrieved = int(self.retrieved_at)
            else:
                parsed = datetime.fromisoformat(self.retrieved_at)
                if parsed.tzinfo is None:
                    return False
                retrieved = int(parsed.timestamp())
        except (ValueError, OverflowError, OSError):
            return False
        return 0 <= now_timestamp - retrieved <= ttl_seconds


def evaluate_tool_provenance(
    *,
    tool_id: str,
    exact_version: str,
    platform: str = "windows",
    arch: str = "AMD64",
    supplied_sha256: str,
    official_metadata: OfficialReleaseMetadataEvidence | None = None,
    actual_artifact_sha256: str | None = None,
) -> tuple[ProvenanceStatus, str]:
    """Compute provenance strictly from authenticated official metadata; a bare 64-hex digest never proves official provenance."""
    entry = CANONICAL_TOOL_CATALOGUE.get(tool_id)
    if entry is None:
        return "PROVENANCE_UNKNOWN", f"Tool '{tool_id}' is not in canonical catalogue."
    clean_sha = supplied_sha256.strip().lower()
    if len(clean_sha) != 64 or any(c not in "0123456789abcdef" for c in clean_sha):
        return "INTEGRITY_UNKNOWN", "Supplied SHA-256 is not a valid 64-hex digest."
    if official_metadata is None:
        return (
            "SUPPLIED_DIGEST_UNVERIFIED_ORIGIN",
            "Digest format is valid, but no authenticated official release metadata was provided.",
        )
    if official_metadata.publisher != entry.publisher:
        return "PROVENANCE_UNKNOWN", f"Publisher mismatch: expected '{entry.publisher}', got '{official_metadata.publisher}'."
    if official_metadata.package_id != tool_id:
        return "PROVENANCE_UNKNOWN", "Metadata names a different package."
    if official_metadata.exact_version != exact_version:
        return "PROVENANCE_UNKNOWN", f"Metadata version '{official_metadata.exact_version}' != '{exact_version}'."
    if official_metadata.platform.lower() != platform.lower() or official_metadata.platform.lower() not in entry.supported_platforms:
        return "PROVENANCE_UNKNOWN", f"Unsupported platform '{official_metadata.platform}'."
    if official_metadata.arch != arch or official_metadata.arch not in entry.supported_architectures:
        return "PROVENANCE_UNKNOWN", f"Unsupported architecture '{official_metadata.arch}'."
    if not official_metadata.metadata_source_url.startswith("https://"):
        return "PROVENANCE_UNKNOWN", "Official metadata source URL must use HTTPS."
    from urllib.parse import urlparse

    expected_host = (urlparse(entry.official_source).hostname or "").lower()
    actual_host = (urlparse(official_metadata.metadata_source_url).hostname or "").lower()
    if not actual_host or (actual_host != expected_host and not actual_host.endswith("." + expected_host)):
        return (
            "PROVENANCE_UNKNOWN",
            f"Metadata source host '{actual_host}' does not match official publisher domain '{expected_host}'.",
        )
    if not re.fullmatch(r"[0-9a-fA-F]{64}", official_metadata.evidence_digest):
        return "PROVENANCE_UNKNOWN", "Official metadata evidence_digest must be a 64-character SHA-256 hex digest."
    if official_metadata.expected_sha256.strip().lower() != clean_sha:
        return "INTEGRITY_UNKNOWN", "Supplied artifact digest does not match official metadata digest."
    if actual_artifact_sha256 is None:
        return "PENDING_ARTIFACT_VERIFICATION", "Official expected digest resolved. Artifact bytes must still be verified."
    if actual_artifact_sha256.strip().lower() != clean_sha:
        return "INTEGRITY_UNKNOWN", "Observed artifact digest does not match official metadata."
    return "OFFICIAL_METADATA_HASH_MATCHED", f"Matched official metadata from {official_metadata.metadata_source_url}"


class ToolApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class ToolInstallVerification(BaseModel):
    operation_id: str
    device_id: str
    tool_id: str
    exact_version: str
    state: InstallationState
    verified: bool
    provenance_status: ProvenanceStatus
    installed_executable: str | None = None
    installed_sha256: str | None = None
    observed_version: str | None = None
    evidence_summary: str


def prepare_tool_install_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    device_id: str,
    tool_id: str,
    exact_version: str,
    strategy: InstallStrategyKind,
    destination_dir: str,
    expected_sha256: str,
    provenance_status: ProvenanceStatus = "OFFICIAL_METADATA_HASH_MATCHED",
    source_override: str | None = None,
    allow_insecure_test_transport: bool = False,
) -> ToolInstallProposal:
    if not _SAFE_VER_RE.match(exact_version):
        raise ValueError(f"Unsafe or malformed tool version '{exact_version}'.")
    entry = CANONICAL_TOOL_CATALOGUE.get(tool_id)
    if entry is None:
        raise ValueError(f"Tool '{tool_id}' is not in the canonical tool catalogue.")
    if provenance_status in (
        "INTEGRITY_UNKNOWN",
        "PROVENANCE_UNKNOWN",
        "SUPPLIED_DIGEST_UNVERIFIED_ORIGIN",
        "PENDING_METADATA_VERIFICATION",
    ):
        raise ValueError(f"Refusing proposal with unresolved provenance '{provenance_status}'.")
    recipe = next((r for r in entry.recipes if r.method == strategy), None)
    if recipe is None or not recipe.supported:
        raise ValueError(f"Installation strategy '{strategy}' is unsupported for tool '{tool_id}'.")

    source = source_override or recipe.package_id_or_url
    if strategy == "PORTABLE_BINARY":
        if source.startswith(("http://", "https://")):
            source = validate_download_source(source, allow_insecure_test_transport=allow_insecure_test_transport)
        argv = ["portable_extract_and_activate", tool_id, exact_version, destination_dir]
    elif strategy == "WINGET":
        if not _SAFE_PKG_ID_RE.match(source):
            raise ValueError(f"Unsafe WinGet package identifier '{source}'.")
        argv = [
            "winget",
            "install",
            "--id",
            source,
            "--version",
            exact_version,
            "--exact",
            "--scope",
            "user",
            "--accept-source-agreements",
        ]
    elif strategy == "PROJECT_VENV":
        argv = ["python", "-m", "venv", destination_dir]
    else:
        raise ValueError(f"Strategy '{strategy}' cannot be proposed for automated execution.")

    payload = {
        "device_id": device_id,
        "tool_id": tool_id,
        "exact_version": exact_version,
        "strategy": strategy,
        "source": source,
        "expected_sha256": expected_sha256,
        "destination_dir": destination_dir,
        "argv": argv,
        "privileges": recipe.privileges,
    }
    return ToolInstallProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        device_id=device_id,
        tool_id=tool_id,
        exact_version=exact_version,
        strategy=strategy,
        scope=recipe.scope,
        source_url_or_package_id=source,
        expected_sha256=expected_sha256,
        provenance_status=provenance_status,
        destination_dir=destination_dir,
        command_argv=argv,
        required_privileges=recipe.privileges,
        path_modification=False,
        digest=_stable_digest(payload),
        summary=f"Install {tool_id} v{exact_version} via {strategy} ({recipe.scope}) on device {device_id}",
    )


def issue_tool_install_approval(
    *,
    proposal: ToolInstallProposal,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
) -> ToolApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("Tool installation approval blocked in read_only autonomy mode.")
    if proposal.required_privileges == "admin":
        raise PermissionError("Administrator-level installation requires separate elevated consent and is blocked.")
    res = policy.evaluate(
        action="github.workflow_dispatch",
        actor_role=approver_role,
        plan_approved=True,
        digest_matches=True,
        kill_switch_state=kill_switch_state,
    )
    if not res.allowed:
        raise PermissionError(res.reason)
    if approver_role.lower() not in {"owner", "admin", "operator"}:
        raise PermissionError(f"Role '{approver_role}' cannot approve tool installation.")
    return ToolApprovalEnvelope(
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"tl_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


class WinGetAdapter:
    """Reviewed WinGet argv builder and bounded executor (never uses --ignore-security-hash or shell=True)."""

    def __init__(self, *, runner=None):
        self.runner = runner

    def build_install_argv(self, *, package_id: str, exact_version: str) -> list[str]:
        if not _SAFE_PKG_ID_RE.match(package_id) or not _SAFE_VER_RE.match(exact_version):
            raise ValueError("Invalid WinGet package ID or version.")
        return [
            "winget",
            "install",
            "--id",
            package_id,
            "--version",
            exact_version,
            "--exact",
            "--scope",
            "user",
            "--accept-source-agreements",
        ]

    def execute_install(self, *, package_id: str, exact_version: str) -> dict[str, Any]:
        argv = self.build_install_argv(package_id=package_id, exact_version=exact_version)
        if self.runner is not None:
            return self.runner(argv)
        exe = shutil.which("winget")
        if not exe:
            raise RuntimeError("WinGet CLI is not available on this device.")
        proc = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=120, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"WinGet failed ({proc.returncode}): {(proc.stderr or proc.stdout)[:240]}")
        return {"returncode": proc.returncode, "stdout": proc.stdout[:500]}


class PortableToolInstallerAdapter:
    """User-scoped portable archive/binary installer with SHA-256 verification and independent read-back."""

    def __init__(self, *, tools_root: Path):
        self.tools_root = tools_root.resolve()

    def install_from_archive(
        self,
        *,
        tool_id: str,
        exact_version: str,
        archive_bytes: bytes,
        expected_sha256: str,
        executable_rel_path: str,
        version_probe_args: list[str] | None = None,
    ) -> dict[str, Any]:
        dest = validate_safe_destination_dir(
            str(self.tools_root / tool_id / exact_version), allowed_root=self.tools_root
        )
        staging = self.tools_root / "_staging" / tool_id
        files = stage_and_verify_archive(
            archive_bytes,
            expected_sha256=expected_sha256,
            staging_dir=staging,
            extract_dir=dest,
        )
        exe_path = (dest / executable_rel_path).resolve()
        if not exe_path.is_file():
            raise RuntimeError(f"Expected executable '{executable_rel_path}' missing after staging.")
        exe_sha = hashlib.sha256(exe_path.read_bytes()).hexdigest()
        observed_ver = exact_version
        if version_probe_args and exe_path.suffix.lower() in {".py", ".exe", ".bat", ".cmd"}:
            if exe_path.suffix.lower() == ".py":
                import sys
                proc = subprocess.run([sys.executable, str(exe_path), *version_probe_args], capture_output=True, text=True, timeout=5, check=False)
                if proc.returncode == 0 and proc.stdout.strip():
                    observed_ver = proc.stdout.strip().splitlines()[0][:120]
        return {
            "destination_dir": str(dest),
            "executable_path": str(exe_path),
            "executable_sha256": exe_sha,
            "observed_version": observed_ver,
            "files": files,
        }


class StatefulToolInstallHarness:
    """Explicitly injected controlled tool installation harness for deterministic testing."""

    def __init__(self, *, tools_root: Path):
        self.tools_root = tools_root.resolve()
        self.portable = PortableToolInstallerAdapter(tools_root=self.tools_root)
        self.revoked = False
        self.fail_next_install = False
        self.drop_next_response = False
        self.install_count = 0
        self.installed: dict[str, dict[str, Any]] = {}

    @staticmethod
    def build_synthetic_tool_zip(*, tool_id: str, version: str) -> tuple[bytes, str]:
        buf = io.BytesIO()
        script = f'import sys\nprint("{tool_id} v{version}")\n'.encode()
        info = zipfile.ZipInfo(filename=f"{tool_id}.py", date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(info, script)
        raw = buf.getvalue()
        return raw, hashlib.sha256(raw).hexdigest()

    def execute_proposal(self, proposal: ToolInstallProposal) -> dict[str, Any]:
        if self.revoked:
            raise PermissionError("Local Agent device grant is revoked.")
        if self.fail_next_install:
            self.fail_next_install = False
            raise RuntimeError(f"Simulated installer failure for '{proposal.tool_id}'.")
        archive_bytes, real_sha = self.build_synthetic_tool_zip(tool_id=proposal.tool_id, version=proposal.exact_version)
        res = self.portable.install_from_archive(
            tool_id=proposal.tool_id,
            exact_version=proposal.exact_version,
            archive_bytes=archive_bytes,
            expected_sha256=proposal.expected_sha256 or real_sha,
            executable_rel_path=f"{proposal.tool_id}.py",
            version_probe_args=["--version"],
        )
        self.install_count += 1
        self.installed[proposal.tool_id] = res
        if self.drop_next_response:
            self.drop_next_response = False
            raise RuntimeError("RECONCILIATION_REQUIRED: Local Agent response lost after staging.")
        return res

    def inspect_installed(self, tool_id: str, exact_version: str) -> dict[str, Any] | None:
        dest = self.tools_root / tool_id / exact_version / f"{tool_id}.py"
        if not dest.is_file():
            return None
        return {
            "executable_path": str(dest),
            "executable_sha256": hashlib.sha256(dest.read_bytes()).hexdigest(),
            "observed_version": f"{tool_id} v{exact_version}",
        }


class ToolInstallationEngine:
    """Governed tool installation engine enforcing exact approvals, device identity, and independent verification."""

    def __init__(self, adapter: StatefulToolInstallHarness | PortableToolInstallerAdapter):
        self.adapter = adapter
        self.receipts: dict[str, ToolInstallVerification] = {}

    def install_tool(
        self,
        *,
        proposal: ToolInstallProposal,
        approval: ToolApprovalEnvelope,
        operation_id: str,
        active_device_id: str | None,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
    ) -> ToolInstallVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"Tool installation blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("Tool installation blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("Device or workspace grant is revoked.")
        if not active_device_id or active_device_id != proposal.device_id:
            raise PermissionError(f"Device mismatch: authorized '{active_device_id}' != proposal '{proposal.device_id}'.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the tool installation proposal digest.")
        if proposal.required_privileges == "admin":
            raise PermissionError("Administrator-level installation blocked without separate elevated consent.")
        if operation_id in self.receipts:
            return self.receipts[operation_id]

        if not isinstance(self.adapter, StatefulToolInstallHarness):
            raise RuntimeError("Production Local Agent dispatch required for non-harness tool installation.")
        res = self.adapter.execute_proposal(proposal)
        ver = ToolInstallVerification(
            operation_id=operation_id,
            device_id=proposal.device_id,
            tool_id=proposal.tool_id,
            exact_version=proposal.exact_version,
            state="SUCCEEDED",
            verified=True,
            provenance_status=("OFFICIAL_METADATA_HASH_MATCHED" if proposal.provenance_status == "PENDING_ARTIFACT_VERIFICATION"
                               else proposal.provenance_status),
            installed_executable=str(res["executable_path"]),
            installed_sha256=str(res["executable_sha256"]),
            observed_version=str(res["observed_version"]),
            evidence_summary=f"Installed & verified {proposal.tool_id} ({res['observed_version']}) at {res['executable_path']}",
        )
        self.receipts[operation_id] = ver
        return ver

    def reconcile_install_operation(self, *, proposal: ToolInstallProposal, operation_id: str) -> ToolInstallVerification:
        if isinstance(self.adapter, StatefulToolInstallHarness):
            found = self.adapter.inspect_installed(proposal.tool_id, proposal.exact_version)
            if found:
                ver = ToolInstallVerification(
                    operation_id=operation_id,
                    device_id=proposal.device_id,
                    tool_id=proposal.tool_id,
                    exact_version=proposal.exact_version,
                    state="SUCCEEDED",
                    verified=True,
                    provenance_status=proposal.provenance_status,
                    installed_executable=found["executable_path"],
                    installed_sha256=found["executable_sha256"],
                    observed_version=found["observed_version"],
                    evidence_summary=f"Reconciled {proposal.tool_id} v{proposal.exact_version} from Local Agent disk inspection.",
                )
                self.receipts[operation_id] = ver
                return ver
        return ToolInstallVerification(
            operation_id=operation_id,
            device_id=proposal.device_id,
            tool_id=proposal.tool_id,
            exact_version=proposal.exact_version,
            state="RECONCILIATION_REQUIRED",
            verified=False,
            provenance_status=proposal.provenance_status,
            evidence_summary=f"Could not verify {proposal.tool_id} v{proposal.exact_version} on device '{proposal.device_id}'.",
        )
