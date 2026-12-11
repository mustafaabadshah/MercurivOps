"""MercurivOps Standalone Read-Only Local Agent (M35)."""

from services.local_agent.agent import LocalAgentClient
from services.local_agent.env_inventory import collect_environment_inventory

__all__ = ["LocalAgentClient", "collect_environment_inventory"]
