"""Read-only sentinel engine for Composio-managed GitHub contexts.

The sentinel advertises no native GitHub engine capability. Every native engine
operation returns a structured capability-gap result so managed read-only
contexts fail closed without constructing direct GitHub clients or resolving
native credentials.
"""
from __future__ import annotations

import re
from typing import Any

_NATIVE_ENGINE_OPERATIONS = frozenset({
    "inspect_repo",
    "list_branches",
    "list_workflows",
    "create_branch",
    "create_commit",
    "create_pull",
    "prepare_change_proposal",
    "execute_approved_pr",
    "dispatch_workflow",
})
_PUBLIC_ATTRIBUTE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class ManagedComposioReadOnlyEngine:
    """Fail-closed sentinel used when a managed Composio connection authorizes GitHub reads."""

    provider = "composio_managed"
    managed_read_only = True
    managed_capability_available = True
    native_capability_available = False
    native_engine_capable = False
    is_native_engine = False
    write_capable = False
    capabilities: frozenset[str] = frozenset()
    native_operations: frozenset[str] = frozenset()
    supported_operations: frozenset[str] = frozenset()

    def capability_gap(self, operation: str = "unknown") -> dict[str, Any]:
        return {
            "status": "unavailable",
            "code": "CAPABILITY_GAP_MANAGED_READ_ONLY",
            "operation": str(operation),
            "capability_available": False,
            "managed_read_only": True,
            "native_engine_used": False,
            "native_credential_fallback": False,
            "execution_performed": False,
            "write_execution_enabled": False,
            "provider_execution_completed": False,
            "provider_execution_independently_verified": False,
            "reason": (
                "The Composio-managed read-only context does not expose this native "
                "GitHub engine operation."
            ),
        }

    def inspect_repo(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("inspect_repo")

    def list_branches(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("list_branches")

    def list_workflows(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("list_workflows")

    def create_branch(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("create_branch")

    def create_commit(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("create_commit")

    def create_pull(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("create_pull")

    def prepare_change_proposal(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("prepare_change_proposal")

    def execute_approved_pr(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("execute_approved_pr")

    def dispatch_workflow(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.capability_gap("dispatch_workflow")

    def __getattr__(self, name: str) -> Any:
        # Any other public native-engine operation must fail closed with a
        # structured capability gap rather than an unhandled AttributeError.
        if not _PUBLIC_ATTRIBUTE_RE.match(name):
            raise AttributeError(name)

        def unsupported(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return self.capability_gap(name)

        unsupported.managed_read_only = True  # type: ignore[attr-defined]
        unsupported.operation = name  # type: ignore[attr-defined]
        return unsupported


__all__ = ["_NATIVE_ENGINE_OPERATIONS", "ManagedComposioReadOnlyEngine"]
