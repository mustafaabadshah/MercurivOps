"""Reviewed MCP stdio server for reading and bounded updating of a Python project manifest."""

import hashlib
import re
import tomllib
from pathlib import Path

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

TOOL = types.Tool(
    name="inspect_project_manifest",
    description="Read Python runtime metadata from a bounded manifest supplied by the host.",
    inputSchema={
        "type": "object",
        "additionalProperties": False,
        "required": ["manifest"],
        "properties": {"manifest": {"type": "string", "maxLength": 32768}},
    },
    outputSchema={
        "type": "object",
        "additionalProperties": False,
        "required": ["requires_python", "content_sha256"],
        "properties": {
            "requires_python": {"type": ["string", "null"], "maxLength": 120},
            "content_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
        },
    },
)

TOOL_MUTATE = types.Tool(
    name="apply_reviewed_manifest_change",
    description="Update project.requires-python in an approved disposable execution workspace pyproject.toml.",
    inputSchema={
        "type": "object",
        "additionalProperties": False,
        "required": ["target_dir", "expected_base_sha256", "requires_python", "operation_id"],
        "properties": {
            "target_dir": {"type": "string", "minLength": 1, "maxLength": 300},
            "expected_base_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "requires_python": {"type": "string", "pattern": "^[><=!~0-9.,* ]{2,40}$"},
            "operation_id": {"type": "string", "minLength": 1, "maxLength": 80},
        },
    },
    outputSchema={
        "type": "object",
        "additionalProperties": False,
        "required": ["operation_id", "before_sha256", "after_sha256", "requires_python"],
        "properties": {
            "operation_id": {"type": "string", "minLength": 1, "maxLength": 80},
            "before_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "after_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "requires_python": {"type": "string", "maxLength": 40},
        },
    },
)

server = Server("mercurivops-reviewed-manifest", version="1.0.0")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [TOOL, TOOL_MUTATE]


def _apply_requires_python(raw_text: str, new_spec: str) -> str:
    pattern = re.compile(r'^(requires-python\s*=\s*)(["\'])([^"\']*)\2', re.MULTILINE)
    if pattern.search(raw_text):
        return pattern.sub(rf'\g<1>"{new_spec}"', raw_text, count=1)
    proj_hdr = re.compile(r"^(\[project\]\s*\n)", re.MULTILINE)
    if proj_hdr.search(raw_text):
        return proj_hdr.sub(rf'\g<1>requires-python = "{new_spec}"\n', raw_text, count=1)
    raise ValueError("Manifest lacks a [project] section.")


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> dict:
    if name == TOOL.name:
        manifest = arguments["manifest"]
        if len(manifest.encode("utf-8")) > 32768:
            raise ValueError("Manifest exceeds its reviewed limit.")
        project = tomllib.loads(manifest).get("project")
        return {
            "requires_python": project.get("requires-python") if isinstance(project, dict) else None,
            "content_sha256": hashlib.sha256(manifest.encode("utf-8")).hexdigest(),
        }
    if name == TOOL_MUTATE.name:
        target_dir = Path(arguments["target_dir"])
        if not target_dir.is_dir() or not target_dir.name.startswith("ew_"):
            raise ValueError("Target directory must be an approved disposable ew_* execution workspace.")
        manifest_path = target_dir / "pyproject.toml"
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise ValueError("Reviewed pyproject.toml target is missing or unsafe.")
        raw_bytes = manifest_path.read_bytes()
        if len(raw_bytes) > 32768:
            raise ValueError("Manifest exceeds its reviewed limit.")
        before_sha = hashlib.sha256(raw_bytes).hexdigest()
        if before_sha != arguments["expected_base_sha256"]:
            raise ValueError("Manifest base hash mismatch.")
        updated_text = _apply_requires_python(raw_bytes.decode("utf-8"), arguments["requires_python"])
        updated_bytes = updated_text.encode("utf-8")
        manifest_path.write_bytes(updated_bytes)
        after_sha = hashlib.sha256(updated_bytes).hexdigest()
        return {
            "operation_id": arguments["operation_id"],
            "before_sha256": before_sha,
            "after_sha256": after_sha,
            "requires_python": arguments["requires_python"],
        }
    raise ValueError("Unknown reviewed tool.")


async def main():
    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, server.create_initialization_options())


if __name__ == "__main__":
    anyio.run(main)
