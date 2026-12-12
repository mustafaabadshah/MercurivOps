"""Configured OIDC authorization-code boundary using maintained PyJWT verification."""

import base64
import hashlib
import hmac
import json
import os
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode, urlsplit

import httpx
import jwt


class IdentityProviderError(ValueError):
    pass


def sha256(value):
    return hashlib.sha256(value.encode()).hexdigest()


def challenge(value):
    return base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()).decode().rstrip("=")


@dataclass(frozen=True)
class OIDCConfig:
    issuer: str
    client_id: str
    redirect_uri: str
    client_secret: str = field(default="", repr=False)
    allowed_origins: tuple[str, ...] = ()
    algorithm: str = "RS256"

    def __post_init__(self):
        for url in (self.issuer, self.redirect_uri):
            parsed = urlsplit(url)
            if (
                parsed.scheme != "https"
                or not parsed.netloc
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
                or "\\" in url
            ):
                raise IdentityProviderError("OIDC requires configured HTTPS endpoints.")
        if not self.client_id or len(self.client_id) > 512 or self.algorithm != "RS256":
            raise IdentityProviderError("Unsupported OIDC client configuration.")
        self.endpoint(self.issuer)

    @classmethod
    def from_environment(cls):
        return cls(
            issuer=os.getenv("MERCURIVOPS_OIDC_ISSUER", ""),
            client_id=os.getenv("MERCURIVOPS_OIDC_CLIENT_ID", ""),
            redirect_uri=os.getenv("MERCURIVOPS_OIDC_REDIRECT_URI", ""),
            client_secret=os.getenv("MERCURIVOPS_OIDC_CLIENT_SECRET", ""),
            allowed_origins=tuple(filter(None, os.getenv("MERCURIVOPS_OIDC_ALLOWED_ORIGINS", "").split(","))),
        )

    def endpoint(self, url):
        if not isinstance(url, str) or len(url) > 2048:
            raise IdentityProviderError("Invalid identity endpoint.")
        parsed = urlsplit(url)
        issuer = urlsplit(self.issuer)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if (
            parsed.scheme != "https"
            or parsed.username
            or parsed.password
            or parsed.fragment
            or parsed.query
            or "\\" in url
            or origin not in {f"{issuer.scheme}://{issuer.netloc}", *self.allowed_origins}
        ):
            raise IdentityProviderError("Untrusted identity endpoint.")
        return url

    @property
    def fingerprint(self):
        return sha256(
            json.dumps([self.issuer, self.client_id, self.redirect_uri, self.allowed_origins, self.algorithm])
        )

    def discovery(self, client):
        data = fetch_json(client, "GET", self.issuer.rstrip("/") + "/.well-known/openid-configuration")
        if data.get("issuer") != self.issuer:
            raise IdentityProviderError("Identity issuer mismatch.")
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            self.endpoint(data.get(name))
        if (
            "code" not in data.get("response_types_supported", [])
            or self.algorithm not in data.get("id_token_signing_alg_values_supported", [])
            or "S256" not in data.get("code_challenge_methods_supported", [])
            or "form_post" not in data.get("response_modes_supported", [])
        ):
            raise IdentityProviderError("Identity provider lacks required protocol support.")
        method = "client_secret_basic" if self.client_secret else "none"
        if method not in data.get("token_endpoint_auth_methods_supported", ["client_secret_basic"]):
            raise IdentityProviderError("Unsupported identity client authentication.")
        return data

    def authorization_url(self, metadata, *, state, nonce, verifier):
        return (
            self.endpoint(metadata["authorization_endpoint"])
            + "?"
            + urlencode(
                {
                    "client_id": self.client_id,
                    "redirect_uri": self.redirect_uri,
                    "response_type": "code",
                    "scope": "openid profile",
                    "state": state,
                    "nonce": nonce,
                    "max_age": 300,
                    "response_mode": "form_post",
                    "code_challenge": challenge(verifier),
                    "code_challenge_method": "S256",
                }
            )
        )

    def exchange(self, client, metadata, *, code, verifier, nonce_hash):
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri,
            "code_verifier": verifier,
            "client_id": self.client_id,
        }
        auth = httpx.BasicAuth(self.client_id, self.client_secret) if self.client_secret else None
        tokens = fetch_json(client, "POST", self.endpoint(metadata["token_endpoint"]), data=data, auth=auth)
        if tokens.get("error") or not isinstance(tokens.get("id_token"), str) or len(tokens["id_token"]) > 32768:
            raise IdentityProviderError("Identity validation failed.")
        jwks = fetch_json(client, "GET", self.endpoint(metadata["jwks_uri"]))
        return self.validate(
            tokens["id_token"], jwks, nonce_hash=nonce_hash, access_token=tokens.get("access_token"), code=code
        )

    def validate(self, token, jwks, *, nonce_hash, access_token=None, code=None):
        try:
            header = jwt.get_unverified_header(token)
            if (
                header.get("alg") != self.algorithm
                or not isinstance(header.get("kid"), str)
                or len(header["kid"]) > 128
                or any(header.get(key) for key in ("crit", "jku", "x5u"))
            ):
                raise IdentityProviderError("Unsupported identity token.")
            keys = jwks.get("keys")
            if not isinstance(keys, list) or not 1 <= len(keys) <= 32:
                raise IdentityProviderError("Invalid signing keys.")
            matched = [key for key in keys if isinstance(key, dict) and key.get("kid") == header["kid"]]
            if len(matched) != 1:
                raise IdentityProviderError("Signing key unavailable.")
            key = matched[0]
            if (
                key.get("kty") != "RSA"
                or key.get("alg", self.algorithm) != self.algorithm
                or key.get("use", "sig") != "sig"
                or "d" in key
                or ("key_ops" in key and "verify" not in key["key_ops"])
            ):
                raise IdentityProviderError("Invalid signing key.")
            signing_key = jwt.PyJWK.from_dict(key, algorithm=self.algorithm)
            if signing_key.key.key_size < 2048:
                raise IdentityProviderError("Signing key is too weak.")
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=[self.algorithm],
                issuer=self.issuer,
                audience=self.client_id,
                leeway=15,
                options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce", "auth_time"]},
            )
            current = int(time.time())
            if (
                not isinstance(claims["sub"], str)
                or not 1 <= len(claims["sub"]) <= 255
                or any(type(claims[k]) is not int for k in ("exp", "iat", "auth_time"))
                or ("nbf" in claims and type(claims["nbf"]) is not int)
                or claims["iat"] < current - 600
                or claims["exp"] <= claims["iat"]
                or not current - 300 <= claims["auth_time"] <= current + 15
                or not isinstance(claims["nonce"], str)
                or not hmac.compare_digest(sha256(claims["nonce"]), nonce_hash)
            ):
                raise IdentityProviderError("Invalid identity claims.")
            if (claims.get("azp") is not None and claims["azp"] != self.client_id) or (
                isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and claims.get("azp") != self.client_id
            ):
                raise IdentityProviderError("Invalid authorized party.")
            for field_name, value in (("at_hash", access_token), ("c_hash", code)):
                if field_name in claims:
                    if not isinstance(value, str) or not isinstance(claims[field_name], str):
                        raise IdentityProviderError("Invalid token binding.")
                    expected = (
                        base64.urlsafe_b64encode(hashlib.sha256(value.encode()).digest()[:16]).decode().rstrip("=")
                    )
                    if not hmac.compare_digest(expected, claims[field_name]):
                        raise IdentityProviderError("Invalid token binding.")
            return claims
        except (jwt.PyJWTError, KeyError, TypeError, ValueError):
            raise IdentityProviderError("Identity validation failed.") from None


def fetch_json(client, method, url, **kwargs):
    with client.stream(method, url, **kwargs) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body) > 262144:
                raise IdentityProviderError("Identity response exceeds the permitted size.")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise IdentityProviderError("Invalid identity response.")
    return value
