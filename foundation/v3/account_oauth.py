"""Server-side account authorization for providers with explicit OAuth contracts."""

import base64
import hashlib
import os
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx
from pydantic import BaseModel, Field


@dataclass(frozen=True)
class OAuthProvider:
    prefix: str
    authorize: str
    token: str
    identity: str
    scopes: str
    login_field: str


PROVIDERS = {
    "github": OAuthProvider("GITHUB_APP", "https://github.com/login/oauth/authorize",
                            "https://github.com/login/oauth/access_token", "https://api.github.com/user",
                            "offline_access", "login"),
    "gitlab": OAuthProvider("GITLAB_OAUTH", "https://gitlab.com/oauth/authorize",
                            "https://gitlab.com/oauth/token", "https://gitlab.com/api/v4/user",
                            "read_api", "username"),
}


class AccountAuthorizationError(ValueError):
    pass


class AccountToken(BaseModel):
    access_token: str = Field(min_length=1, max_length=8192, repr=False)
    refresh_token: str | None = Field(default=None, max_length=8192, repr=False)
    expires_at: int | None = None


@dataclass(frozen=True)
class OAuthConfig:
    provider_id: str
    provider: OAuthProvider
    client_id: str
    client_secret: str = field(repr=False)
    callback: str

    def authorization_url(self, state: str, verifier: str) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
        return self.provider.authorize + "?" + urlencode({
            "client_id": self.client_id, "redirect_uri": self.callback, "state": state,
            "scope": self.provider.scopes, "response_type": "code", "code_challenge": challenge,
            "code_challenge_method": "S256",
        })

    def exchange(self, client: httpx.Client, **grant: str) -> AccountToken:
        response = client.post(self.provider.token, data={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "redirect_uri": self.callback, **grant,
        }, headers={"Accept": "application/json"})
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("error") or str(data.get("token_type", "")).lower() != "bearer":
            raise AccountAuthorizationError("Provider declined the token exchange.")
        if self.provider_id == "gitlab":
            scopes = data.get("scope")
            if not isinstance(scopes, str) or "read_api" not in scopes.split():
                raise AccountAuthorizationError("GitLab did not grant the required API read permission.")
        expires_in = data.get("expires_in")
        if expires_in is not None and (type(expires_in) is not int or expires_in <= 0):
            raise AccountAuthorizationError("Provider returned invalid token expiry.")
        return AccountToken(access_token=data.get("access_token"), refresh_token=data.get("refresh_token"),
                            expires_at=int(time.time()) + expires_in if expires_in is not None else None)

    def read_identity(self, client: httpx.Client, token: AccountToken) -> tuple[str, str]:
        response = client.get(self.provider.identity, headers={"Authorization": f"Bearer {token.access_token}", "Accept": "application/json"})
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise AccountAuthorizationError("Provider account could not be verified.")
        account_id, login = data.get("id"), data.get(self.provider.login_field)
        if type(account_id) is not int or account_id <= 0 or not isinstance(login, str) or not login.strip() or len(login) > 100:
            raise AccountAuthorizationError("Provider account could not be verified.")
        return str(account_id), login.strip()


def config_for(provider_id: str) -> OAuthConfig | None:
    provider = PROVIDERS.get(provider_id)
    if provider is None:
        return None
    origin = os.getenv("MERCURIVOPS_PUBLIC_API", "").strip().rstrip("/")
    client_id = os.getenv(provider.prefix + "_CLIENT_ID", "").strip()
    client_secret = os.getenv(provider.prefix + "_CLIENT_SECRET", "").strip()
    try:
        target = urlsplit(origin)
    except ValueError:
        return None
    loopback = target.scheme == "http" and target.hostname in {"localhost", "127.0.0.1", "::1"}
    if not (client_id and client_secret and target.hostname and (target.scheme == "https" or loopback)
            and not (target.username or target.password or target.path or target.query or target.fragment)):
        return None
    return OAuthConfig(provider_id, provider, client_id, client_secret,
                       f"{origin}/api/v1/account-authorization/{provider_id}/callback")
