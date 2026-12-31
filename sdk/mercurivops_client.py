import json
import os
from urllib.parse import quote

import httpx


class MercurivOpsClient:
    """Lightweight Python SDK for the MercurivOps /api/v1 control plane."""

    def __init__(self, base_url: str | None = None, token: str | None = None, timeout: float = 30.0):
        self.base_url = (base_url or os.getenv("MERCURIVOPS_API_URL", "http://127.0.0.1:8100")).rstrip("/")
        self.token = token or os.getenv("MERCURIVOPS_API_TOKEN", "")
        self.timeout = timeout

    def _headers(self):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def health(self):
        return httpx.get(f"{self.base_url}/api/v1/ready", headers=self._headers(), timeout=self.timeout).json()

    def overview(self, workspace_id: str):
        r = httpx.get(
            f"{self.base_url}/api/v1/workspaces/{workspace_id}/overview",
            headers=self._headers(),
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()

    def run_evaluations(self, workspace_id: str):
        r = httpx.get(
            f"{self.base_url}/api/v1/workspaces/{workspace_id}/evaluations/run",
            headers=self._headers(),
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()

    def ask(self, workspace_id: str, question: str, repository_id: str | None = None):
        chunks = []
        with httpx.stream(
            "POST",
            f"{self.base_url}/api/v1/workspaces/{workspace_id}/chat",
            headers=self._headers(),
            json={"question": question, "repository_id": repository_id, "mode": "auto", "task_type": "auto"},
            timeout=self.timeout,
        ) as resp:
            resp.raise_for_status()
            event_type = ""
            for line in resp.iter_lines():
                if line.startswith("event: "):
                    event_type = line[7:]
                elif line.startswith("data: ") and event_type == "delta":
                    chunks.append(json.loads(line[6:]))
        return "".join(chunks)

    def open(self, what: str, id: str = "", text: str = ""):
        """The API for other UIs, see docs/api/UNIFIED_API.md. ``what`` is one of OPEN; a change can take minutes."""
        method, path = OPEN[what]
        answer = httpx.request(method, f"{self.base_url}/api/v1/open{path.format(quote(id, safe=''))}", headers=self._headers(),
                               timeout=max(self.timeout, 600.0), json={"text": text} if method == "POST" else None)
        if answer.is_error:
            raise RuntimeError(f"{answer.status_code}: {answer.json().get('detail')}")
        return answer.json()


# What is wanted, and its address. {} is the id of a project, or of a chat for the last two.
OPEN = {
    "projects": ("GET", "/projects"),
    "project": ("GET", "/projects/{}"),
    "changes": ("GET", "/projects/{}/changes"),
    "change": ("POST", "/projects/{}/changes"),
    "ask": ("POST", "/projects/{}/chats"),
    "chat": ("GET", "/chats/{}"),
    "continue": ("POST", "/chats/{}"),
}
