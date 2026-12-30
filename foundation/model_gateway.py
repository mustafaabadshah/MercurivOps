"""One credential-free resolution contract for direct and graph model paths.

The caller resolves workspace credentials after current authorization. This module
never reads provider keys from the process environment or selects a paid account.
Local configuration is not evidence of live provider connectivity.
"""

import importlib.util
import os
import re
from dataclasses import dataclass, field

from foundation import custom_server, models


class ModelConfigurationError(models.ProviderError, ValueError):
    pass


@dataclass(frozen=True)
class ModelResolution:
    requested_provider: str | None
    requested_model: str | None
    effective_provider: str | None
    effective_model: str | None
    protocol: str | None
    state: str
    reason: str
    streaming: bool = False
    tool_calling: bool = False
    structured_output: bool = False
    credential_reference: str | None = field(default=None, repr=False)
    adapter: models.Provider | None = field(default=None, repr=False)

    @property
    def ready(self):
        return self.state in {"READY_TO_ATTEMPT", "LOCAL_EVIDENCE"}

    def require(self, *, agent=False):
        if not self.ready:
            raise ModelConfigurationError(self.reason)
        if agent and not self.tool_calling:
            raise ModelConfigurationError("Tool calling is not qualified for this configuration. Use general Q&A or choose a supported agent model.")
        return self

    def public(self):
        return {
            "requested_provider": self.requested_provider,
            "requested_model": self.requested_model,
            "effective_provider": self.effective_provider,
            "effective_model": self.effective_model,
            "protocol": self.protocol,
            "state": self.state,
            "reason": self.reason,
            "ready_to_attempt": self.ready,
            "externally_verified": False,
            "streaming": self.streaming,
            "tool_calling": self.tool_calling,
            "agent_ready": self.ready and self.tool_calling,
            "structured_output": self.structured_output,
            "fallback_policy": "explicit_route_only",
        }


def resolve_model(provider, model=None, *, api_key=None, credential_reference=None, adapter=None):
    if not provider:
        return ModelResolution(None, None, None, None, None, "NO_MODEL_CONFIGURED", "Connect a model to start, or explicitly choose Local evidence.")
    if provider == "local":
        if model not in {None, "", "mercurivops-local-evidence"}:
            return ModelResolution(provider, model, None, None, "local", "UNSUPPORTED_CONFIGURATION", "Local evidence has no selectable model.")
        return ModelResolution(provider, model or None, provider, "mercurivops-local-evidence", "local", "LOCAL_EVIDENCE", "Evidence only; no model reasoning or paid calls.", True, True)
    # A workspace's own server is passed in; every other provider comes from the fixed list.
    adapter = adapter or models.available_providers().get(provider)
    effective = (model or (os.getenv(adapter.model_env) if adapter else "") or (adapter.default_model if adapter else "") or "").strip()
    base = dict(requested_provider=provider, requested_model=model or None, effective_provider=provider,
                effective_model=effective or None, protocol=adapter.protocol if adapter else None,
                credential_reference=credential_reference, adapter=adapter)
    if not adapter or adapter.protocol not in {"openai", "anthropic"}:
        return ModelResolution(**base, state="UNSUPPORTED_CONFIGURATION", reason="The selected provider protocol is unsupported.")
    known = custom_server.valid_model_id(effective) if provider == "custom" else re.fullmatch(r"[A-Za-z0-9_./:@+-]{1,200}", effective)
    if not effective or not known:
        return ModelResolution(**base, state="UNSUPPORTED_CONFIGURATION", reason="Enter the exact model ID from your provider.")
    if adapter.requires_key and not (api_key or "").strip():
        return ModelResolution(**base, state="MISSING_CREDENTIALS", reason="Add an authorized workspace API key for the selected model.")
    tools = "tools" in adapter.capabilities
    if provider == "anthropic" and importlib.util.find_spec("langchain_anthropic") is None:
        tools = False
    return ModelResolution(**base, state="READY_TO_ATTEMPT",
                           reason="Configured locally; provider access and model capabilities are not live verified.",
                           streaming="streaming" in adapter.capabilities, tool_calling=tools,
                           structured_output="structured" in adapter.capabilities)
