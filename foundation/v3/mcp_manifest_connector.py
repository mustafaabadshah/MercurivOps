"""Reviewed stdio MCP read, using the same project authority as other connectors."""

import hashlib
import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Annotated, Literal

from pydantic import Field

from foundation.v3.connector_contract import (
    ConnectorDefinition,
    ConnectorRegistry,
    Contract,
    OperationContract,
    ProjectReadAdapter,
    ProjectReadContext,
    RegisteredOperation,
    ReviewedMCPServer,
)
from foundation.v3.project_manifest_connector import (
    ManifestInput,
    PythonRequirement,
    inspect_python,
    manifest,
    supports,
)

CONNECTOR_ID = "mcp-reviewed-manifest"
CAPABILITY_ID = "mcp-reviewed-manifest.python.inspect"
MUTATE_CAPABILITY_ID = "mcp-reviewed-manifest.python.update"
SERVER_ID = "mercurivops-reviewed-manifest"
SERVER_VERSION = "1.0.0"
PROTOCOL = "2025-11-25"
SDK_VERSION = "1.30.0"
TOOL_NAME = "inspect_project_manifest"
MUTATE_TOOL_NAME = "apply_reviewed_manifest_change"
SERVER = Path(__file__).resolve().parents[2] / "services" / "mcp_reviewed_manifest.py"
SERVER_SHA256 = "1b8e85f54ebdedc3989dc31c34cb5a23c3e8041f08b771ec9f51c312c16ef077"
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
INPUT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["manifest"],
    "properties": {"manifest": {"type": "string", "maxLength": 32768}},
}
OUTPUT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["requires_python", "content_sha256"],
    "properties": {
        "requires_python": {"type": ["string", "null"], "maxLength": 120},
        "content_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
    },
}
MUTATE_INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["target_dir", "expected_base_sha256", "requires_python", "operation_id"],
    "properties": {
        "target_dir": {"type": "string", "minLength": 1, "maxLength": 300},
        "expected_base_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "requires_python": {"type": "string", "pattern": "^[><=!~0-9.,* ]{2,40}$"},
        "operation_id": {"type": "string", "minLength": 1, "maxLength": 80},
    },
}
MUTATE_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["operation_id", "before_sha256", "after_sha256", "requires_python"],
    "properties": {
        "operation_id": {"type": "string", "minLength": 1, "maxLength": 80},
        "before_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "after_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        "requires_python": {"type": "string", "maxLength": 40},
    },
}
PROCESS_SLOTS = BoundedSemaphore(2)


@dataclass(frozen=True)
class ReviewedTool:
    name: str
    digest: str


class MCPManifestEvidence(PythonRequirement):
    protocol_version: str
    server_identity: str
    tool_schema_digest: str


class MCPMutationProposal(Contract):
    exec_workspace_id: str = Field(pattern=r"^ew_[a-f0-9]{12}$")
    requires_python: str = Field(pattern=r"^[><=!~0-9.,* ]{2,40}$")
    expected_base_sha256: Sha256
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")


class MCPMutationIntent(Contract):
    operation_id: str
    workspace_id: str
    project_id: str
    actor_id: str
    connector_id: Literal["mcp-reviewed-manifest"] = CONNECTOR_ID
    instance_id: str
    server_identity: Literal["mercurivops-reviewed-manifest"] = SERVER_ID
    server_version: Literal["1.0.0"] = SERVER_VERSION
    server_sha256: Literal[SERVER_SHA256] = SERVER_SHA256
    protocol_version: Literal["2025-11-25"] = PROTOCOL
    tool_name: Literal["apply_reviewed_manifest_change"] = MUTATE_TOOL_NAME
    tool_schema_digest: Sha256
    capability_id: Literal["mcp-reviewed-manifest.python.update"] = MUTATE_CAPABILITY_ID
    exec_workspace_id: str = Field(pattern=r"^ew_[a-f0-9]{12}$")
    source_snapshot: Sha256
    expected_base_sha256: Sha256
    expected_post_sha256: Sha256
    requires_python: str = Field(pattern=r"^[><=!~0-9.,* ]{2,40}$")
    plan_revision: Literal[1] = 1
    deadline: int
    idempotency_key: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,80}$")
    sdk_mode: Literal["plan", "execute", "autopilot"] = "execute"

    def digest(self) -> str:
        return hashlib.sha256(canonical(self.model_dump(mode="json"))).hexdigest()


class MCPMutationEvidence(Contract):
    operation_id: str
    status: Literal["SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED"]
    connector_id: str = CONNECTOR_ID
    instance_id: str
    capability_id: str = MUTATE_CAPABILITY_ID
    protocol_version: str = PROTOCOL
    server_identity: str = SERVER_ID
    server_sha256: str = SERVER_SHA256
    tool_schema_digest: str
    exec_workspace_id: str
    before_sha256: str
    after_sha256: str
    requires_python: str | None
    source_preserved: bool
    verification: Literal["verified", "mismatch", "unavailable"]


def canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


def schema_digest(inputs: dict, outputs: dict) -> str:
    return hashlib.sha256(canonical({"input": inputs, "output": outputs})).hexdigest()


def review_tool(tool) -> ReviewedTool:
    # Exact reviewed schemas avoid reference resolution and recursive evaluation.
    if len(tool.description or "") > 400:
        raise ValueError("The MCP tool does not match the reviewed contract.")
    if tool.name == TOOL_NAME and tool.inputSchema == INPUT_SCHEMA and tool.outputSchema == OUTPUT_SCHEMA:
        return ReviewedTool(tool.name, schema_digest(tool.inputSchema, tool.outputSchema))
    if tool.name == MUTATE_TOOL_NAME and tool.inputSchema == MUTATE_INPUT_SCHEMA and tool.outputSchema == MUTATE_OUTPUT_SCHEMA:
        return ReviewedTool(tool.name, schema_digest(tool.inputSchema, tool.outputSchema))
    raise ValueError("The MCP tool does not match the reviewed contract.")


async def discover_all(session) -> dict[str, ReviewedTool]:
    initialized = await session.initialize()
    capabilities = initialized.capabilities
    if (initialized.protocolVersion != PROTOCOL or initialized.serverInfo.name != SERVER_ID
            or initialized.serverInfo.version != SERVER_VERSION or capabilities.tools is None
            or capabilities.resources is not None or capabilities.prompts is not None
            or capabilities.tools.listChanged is True):
        raise ValueError("The MCP server does not match the reviewed identity and capabilities.")
    tools = await session.list_tools()
    if tools.nextCursor is not None or len(tools.tools) != 2:
        raise ValueError("The MCP catalogue differs from the reviewed manifest.")
    reviewed = {t.name: review_tool(t) for t in tools.tools}
    if set(reviewed) != {TOOL_NAME, MUTATE_TOOL_NAME}:
        raise ValueError("The MCP catalogue is missing required reviewed tools.")
    return reviewed


async def discover(session) -> ReviewedTool:
    return (await discover_all(session))[TOOL_NAME]


async def reviewed_exchange(session, manifest_text: str | None):
    tool = await discover(session)
    if manifest_text is None:
        return tool
    result = await session.call_tool(tool.name, {"manifest": manifest_text})
    if result.isError or result.structuredContent is None:
        raise ValueError("The MCP operation did not return verified structured data.")
    data = result.structuredContent
    if len(canonical(data)) > 1024 or set(data) != {"requires_python", "content_sha256"}:
        raise ValueError("The MCP operation returned an invalid or oversized payload.")
    return tool, data


async def stdio_exchange(server_source: bytes, manifest_text: str | None, timeout_seconds: float = 20.0):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with TemporaryDirectory(prefix="mercurivops-mcp-") as directory, open(os.devnull, "w") as diagnostics:
        entrypoint = Path(directory) / SERVER.name
        entrypoint.write_bytes(server_source)
        parameters = StdioServerParameters(
            command=str(Path(sys.executable).absolute()), args=["-I", str(entrypoint)], cwd=directory,
            env={**dict.fromkeys(("APPDATA", "HOME", "LOCALAPPDATA", "TEMP", "USERPROFILE"), directory), "PATH": ""},
        )
        with anyio.fail_after(timeout_seconds):
            async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    return await reviewed_exchange(session, manifest_text)


def exchange(manifest_text: str | None = None, *, outer_deadline: float | None = None, kill_switch_state: str = "OFF"):
    from time import monotonic

    import anyio

    if kill_switch_state not in {"OFF", "normal"}:
        raise PermissionError("Emergency Halt prevents protected MCP operations.")
    timeout_seconds = 20.0
    if outer_deadline is not None:
        remaining = outer_deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Shared turn deadline expired before MCP execution.")
        timeout_seconds = min(20.0, max(0.05, remaining))
    server_source = SERVER.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(server_source).hexdigest() != SERVER_SHA256:
        raise ValueError("Reviewed MCP server integrity verification failed.")
    if not PROCESS_SLOTS.acquire(blocking=False):
        raise TimeoutError("All reviewed MCP execution slots are occupied.")
    try:
        return anyio.run(stdio_exchange, server_source, manifest_text, timeout_seconds)
    except (TimeoutError, ValueError):
        raise
    except (ExceptionGroup, OSError):
        raise ValueError("The reviewed MCP transport or operation failed.") from None
    finally:
        PROCESS_SLOTS.release()


def compute_expected_post_bytes(raw_bytes: bytes, requires_python: str) -> bytes:
    raw_text = raw_bytes.decode("utf-8")
    pattern = re.compile(r'^(requires-python\s*=\s*)(["\'])([^"\']*)\2', re.MULTILINE)
    if pattern.search(raw_text):
        return pattern.sub(rf'\g<1>"{requires_python}"', raw_text, count=1).encode("utf-8")
    proj_hdr = re.compile(r"^(\[project\]\s*\n)", re.MULTILINE)
    if proj_hdr.search(raw_text):
        return proj_hdr.sub(rf'\g<1>requires-python = "{requires_python}"\n', raw_text, count=1).encode("utf-8")
    raise ValueError("Manifest lacks a [project] section.")


async def stdio_mutate_exchange(
    server_source: bytes,
    target_dir: str,
    expected_base_sha256: str,
    requires_python: str,
    operation_id: str,
    timeout_seconds: float = 20.0,
):
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with TemporaryDirectory(prefix="mercurivops-mcp-") as directory, open(os.devnull, "w") as diagnostics:
        entrypoint = Path(directory) / SERVER.name
        entrypoint.write_bytes(server_source)
        parameters = StdioServerParameters(
            command=str(Path(sys.executable).absolute()),
            args=["-I", str(entrypoint)],
            cwd=directory,
            env={**dict.fromkeys(("APPDATA", "HOME", "LOCALAPPDATA", "TEMP", "USERPROFILE"), directory), "PATH": ""},
        )
        with anyio.fail_after(timeout_seconds):
            async with stdio_client(parameters, errlog=diagnostics) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    tools = await discover_all(session)
                    tool = tools[MUTATE_TOOL_NAME]
                    result = await session.call_tool(
                        tool.name,
                        {
                            "target_dir": target_dir,
                            "expected_base_sha256": expected_base_sha256,
                            "requires_python": requires_python,
                            "operation_id": operation_id,
                        },
                    )
                    if result.isError or result.structuredContent is None:
                        raise ValueError("The MCP mutation did not return verified structured data.")
                    data = result.structuredContent
                    if len(canonical(data)) > 1024 or set(data) != {
                        "operation_id",
                        "before_sha256",
                        "after_sha256",
                        "requires_python",
                    }:
                        raise ValueError("The MCP mutation returned an invalid or oversized payload.")
                    return tool, data


def mutate_exchange(
    target_dir: str,
    expected_base_sha256: str,
    requires_python: str,
    operation_id: str,
    *,
    outer_deadline: float | None = None,
    kill_switch_state: str = "OFF",
):
    from time import monotonic

    import anyio

    if kill_switch_state not in {"OFF", "normal"}:
        raise PermissionError("Emergency Halt prevents protected MCP mutations.")
    timeout_seconds = 20.0
    if outer_deadline is not None:
        remaining = outer_deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Shared turn deadline expired before MCP mutation.")
        timeout_seconds = min(20.0, max(0.05, remaining))
    server_source = SERVER.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(server_source).hexdigest() != SERVER_SHA256:
        raise ValueError("Reviewed MCP server integrity verification failed.")
    if not PROCESS_SLOTS.acquire(blocking=False):
        raise TimeoutError("All reviewed MCP execution slots are occupied.")
    try:
        return anyio.run(
            stdio_mutate_exchange,
            server_source,
            target_dir,
            expected_base_sha256,
            requires_python,
            operation_id,
            timeout_seconds,
        )
    except (TimeoutError, ValueError):
        raise
    except (ExceptionGroup, OSError):
        raise ValueError("The reviewed MCP mutation transport or operation failed.") from None
    finally:
        PROCESS_SLOTS.release()


def _is_reparse_or_symlink(path: Path) -> bool:
    if path.is_symlink():
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(str(path)):
        return True
    try:
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        if attrs & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT on Windows
            return True
    except OSError:
        return True
    return False


def validate_disposable_workspace_containment(
    workspace_root: str | Path,
    base_dir: str | Path,
    source_root: str | Path | None = None,
) -> Path:
    """Verify authoritative containment inside base_dir, rejecting symlinks, junctions, and source overlap."""
    raw_ws = Path(workspace_root)
    if _is_reparse_or_symlink(raw_ws):
        raise ValueError("Disposable workspace root must not be a symlink or junction.")
    ws_resolved = raw_ws.resolve(strict=True)
    base_resolved = Path(base_dir).resolve(strict=True)
    if ws_resolved == base_resolved or not ws_resolved.is_relative_to(base_resolved):
        raise ValueError("Disposable workspace escapes authoritative base directory.")
    if source_root is not None and Path(source_root).resolve() == ws_resolved:
        raise ValueError("Disposable workspace must not alias original source directory.")
    manifest_path = ws_resolved / "pyproject.toml"
    if manifest_path.exists() and _is_reparse_or_symlink(manifest_path):
        raise ValueError("Manifest target must not be a symlink or reparse point.")
    return ws_resolved


def verify_disposable_manifest_effect(
    workspace_root: str | Path,
    *,
    expected_base_sha256: str,
    expected_post_sha256: str,
    expected_requires_python: str,
    source_root: str | Path | None = None,
    expected_source_sha256: str | None = None,
    expected_base_hashes: dict[str, str] | None = None,
) -> dict:
    """Independently inspect actual disposable workspace pyproject.toml, sibling files, and original source preservation."""
    ws_path = Path(workspace_root)
    target = ws_path / "pyproject.toml"
    source_preserved = True
    if source_root is not None and expected_source_sha256 is not None:
        src_file = Path(source_root) / "pyproject.toml"
        source_preserved = (
            src_file.is_file()
            and not _is_reparse_or_symlink(src_file)
            and hashlib.sha256(src_file.read_bytes()).hexdigest() == expected_source_sha256
        )
    if not target.is_file() or _is_reparse_or_symlink(target):
        return {
            "status": "RECONCILIATION_REQUIRED",
            "verification": "unavailable",
            "actual_post_sha256": "",
            "actual_requires_python": None,
            "source_preserved": source_preserved,
            "reason": "Disposable manifest target is missing or unsafe.",
        }
    if expected_base_hashes is not None:
        actual_other = {
            p.relative_to(ws_path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in ws_path.rglob("*")
            if p.is_file() and ".git" not in p.parts
        }
        expected_other = {k: v for k, v in expected_base_hashes.items() if k != "pyproject.toml"}
        actual_non_manifest = {k: v for k, v in actual_other.items() if k != "pyproject.toml"}
        if actual_non_manifest != expected_other:
            return {
                "status": "RECONCILIATION_REQUIRED",
                "verification": "mismatch",
                "actual_post_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                "actual_requires_python": None,
                "source_preserved": source_preserved,
                "reason": "Unexpected sibling file modification detected in disposable workspace.",
            }
    actual_bytes = target.read_bytes()
    actual_sha = hashlib.sha256(actual_bytes).hexdigest()
    try:
        parsed = tomllib.loads(actual_bytes.decode("utf-8"))
        proj = parsed.get("project")
        actual_req = proj.get("requires-python") if isinstance(proj, dict) else None
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        actual_req = None

    if actual_sha == expected_post_sha256 and actual_req == expected_requires_python and source_preserved:
        return {
            "status": "SUCCEEDED",
            "verification": "verified",
            "actual_post_sha256": actual_sha,
            "actual_requires_python": actual_req,
            "source_preserved": source_preserved,
            "reason": "Independent disk hash and TOML requirement match approved effect.",
        }
    if actual_sha == expected_base_sha256 and source_preserved:
        return {
            "status": "FAILED",
            "verification": "mismatch",
            "actual_post_sha256": actual_sha,
            "actual_requires_python": actual_req,
            "source_preserved": source_preserved,
            "reason": "No target mutation occurred; file still matches pre-operation base hash.",
        }
    return {
        "status": "RECONCILIATION_REQUIRED",
        "verification": "mismatch",
        "actual_post_sha256": actual_sha,
        "actual_requires_python": actual_req,
        "source_preserved": source_preserved,
        "reason": "Partial or unexpected target state detected on disk.",
    }


def _call_exchange(raw: str | None = None, context: ProjectReadContext | None = None):
    import inspect as py_inspect
    from time import monotonic

    outer_deadline = getattr(context, "outer_deadline", None) if context else None
    kill_switch_state = getattr(context, "kill_switch_state", "normal") if context else "normal"
    if kill_switch_state not in {"OFF", "normal"}:
        raise PermissionError("Emergency Halt prevents protected MCP operations.")
    if outer_deadline is not None and monotonic() >= outer_deadline:
        raise TimeoutError("Shared turn deadline expired before MCP execution.")
    sig = py_inspect.signature(exchange)
    if "outer_deadline" in sig.parameters:
        return exchange(raw, outer_deadline=outer_deadline, kill_switch_state=kill_switch_state)
    return exchange(raw)


def inspect(arguments: ManifestInput, context: ProjectReadContext) -> MCPManifestEvidence:
    expected = inspect_python(arguments, context)
    raw = manifest(context.snapshot)
    if raw is None or len(raw.encode("utf-8")) > 32768:
        raise ValueError("The reviewed manifest is unavailable.")
    tool, result = _call_exchange(raw, context)
    if (result["requires_python"], result["content_sha256"]) != (expected.requires_python, expected.content_sha256):
        raise ValueError("MCP evidence differs from the authorized snapshot.")
    return MCPManifestEvidence(
        path=expected.path, requires_python=result["requires_python"], content_sha256=result["content_sha256"],
        source_revision=expected.source_revision, protocol_version=PROTOCOL, server_identity=SERVER_ID,
        tool_schema_digest=tool.digest,
    )


def verify(output: MCPManifestEvidence, context: ProjectReadContext) -> bool:
    expected = inspect_python(ManifestInput(), context)
    return (
        (output.path, output.requires_python, output.content_sha256, output.source_revision)
        == (expected.path, expected.requires_python, expected.content_sha256, expected.source_revision)
        and output.tool_schema_digest == schema_digest(INPUT_SCHEMA, OUTPUT_SCHEMA)
        and output.server_identity == SERVER_ID and output.protocol_version == PROTOCOL
    )


def health(context: ProjectReadContext | None = None) -> bool:
    try:
        _call_exchange(None, context)
        return True
    except (OSError, PermissionError, TimeoutError, ValueError):
        return False


def register_mcp_manifest(registry: ConnectorRegistry) -> None:
    if find_spec("mcp") is None or not SERVER.is_file():
        return
    try:
        if version("mcp") != SDK_VERSION:
            return
    except PackageNotFoundError:
        return
    definition = ConnectorDefinition(
        connector_id=CONNECTOR_ID, version="1.0.0", name="Reviewed MCP project manifest",
        technology="mcp", provider="mercurivops", category="project_metadata", mechanism="mcp",
        description="Inspect the indexed Python manifest through the reviewed local stdio MCP server.",
        environments=("control_plane",), authentication_methods=("workspace_session",),
        minimum_compatibility=PROTOCOL, maturity="T4", trust="first_party",
        dependencies=(f"mcp=={SDK_VERSION}",), evidence=(f"sha256:{SERVER_SHA256}",),
        reviewed_mcp=ReviewedMCPServer(
            server_identity=SERVER_ID, server_version=SERVER_VERSION, transport="stdio", protocol_revision=PROTOCOL,
            entrypoint_sha256=SERVER_SHA256, tool_name=TOOL_NAME, input_schema=INPUT_SCHEMA, output_schema=OUTPUT_SCHEMA,
        ),
    )
    operation = OperationContract(
        capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="Inspect Python requirement over MCP",
        environment="control_plane", required_permissions=("project:read",), risk="R0", max_autonomy="L0",
        mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only",
        timeout_seconds=20, max_response_bytes=2048, verification="independent_manifest_hash_and_schema", maturity="T4",
    )
    registry.register_project_read(ProjectReadAdapter(
        definition, Contract, (RegisteredOperation(operation, ManifestInput, MCPManifestEvidence, inspect, verify),),
        supports, health,
    ))
    mutate_operation = OperationContract(
        capability_id=MUTATE_CAPABILITY_ID, connector_id=CONNECTOR_ID,
        name="Update Python requirement in disposable manifest over MCP",
        environment="control_plane", required_permissions=("project:read", "project:write"),
        risk="R2", max_autonomy="L2", mutates_state=True, supports_dry_run=False,
        approval="step", idempotency="operation_id_and_base_hash",
        timeout_seconds=10, max_response_bytes=2048,
        verification="independent_disposable_pyproject_hash", maturity="T4",
        evidence=(f"sha256:{SERVER_SHA256}",),
    )
    registry.register_project_operation(
        CONNECTOR_ID,
        "1.0.0",
        RegisteredOperation(
            mutate_operation,
            MCPMutationProposal,
            MCPMutationEvidence,
            lambda *_args: MCPMutationEvidence(
                operation_id="op_contract", status="FAILED", instance_id="mcp",
                tool_schema_digest=schema_digest(MUTATE_INPUT_SCHEMA, MUTATE_OUTPUT_SCHEMA),
                exec_workspace_id="ew_000000000000", before_sha256="0" * 64, after_sha256="0" * 64,
                requires_python=None, source_preserved=True, verification="unavailable",
            ),
            None,
        ),
    )
