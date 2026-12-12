"""R1.2 image qualification, executed without network or host runtime state."""
import json
import os
import sys
import time
from importlib.metadata import version
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from foundation import app as api
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.identity import allowed_methods
from foundation.oidc import IdentityProviderError, OIDCConfig, sha256
from foundation.persistence import SCHEMA_REVISION, PersistenceUnavailable

assert Path("/app/migrations/versions/r12_001_identity_authority.py").exists()
assert not Path("/app/.git").exists()
assert not list(Path("/app/foundation").rglob("__pycache__"))
private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))
key.update(kid="image-fixture", alg="RS256", use="sig")
config = OIDCConfig("https://issuer.example.test", "image-client", "https://api.example.test/auth/oidc/callback")
current = int(time.time())
claims = {"iss": config.issuer, "sub": "image-fixture", "aud": config.client_id, "iat": current,
          "exp": current+300, "auth_time": current, "nonce": "image-fixture-nonce"}
token = jwt.encode(claims, private, algorithm="RS256", headers={"kid": "image-fixture"})
assert config.validate(token, {"keys": [key]}, nonce_hash=sha256(claims["nonce"]))["sub"] == "image-fixture"
try:
    config.validate(token, {"keys": [key]}, nonce_hash=sha256("wrong-nonce"))
except IdentityProviderError:
    pass
else:
    raise AssertionError("The image accepted a foreign OIDC nonce.")
with TestClient(api.app) as client:
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
    assert client.get("/auth/methods").json() == {"password": True, "github": True, "oidc": False, "native_oidc": False}
os.environ["MERCURIVOPS_PERSISTENCE_MODE"] = "production"
os.environ.pop("MERCURIVOPS_AUTH_METHODS", None)
for constructor in (api.create_app, MercurivOpsAgentRuntime):
    try:
        constructor()
    except PersistenceUnavailable:
        pass
    else:
        raise AssertionError("Production silently selected development storage.")
try:
    allowed_methods(production=True, origin="https://workspace.example.test")
except PersistenceUnavailable:
    pass
else:
    raise AssertionError("Missing production authentication policy was accepted.")
try:
    api.create_app("postgresql+psycopg://127.0.0.1:1/unavailable")
except PersistenceUnavailable:
    pass
else:
    raise AssertionError("Unreachable production storage was accepted.")
print(json.dumps({"python": sys.version.split()[0], "revision": SCHEMA_REVISION,
    "versions": {name: version(name) for name in ("deepagents", "langgraph", "langgraph-checkpoint-postgres", "PyJWT", "cryptography")},
    "network_disabled_health_methods_and_fail_closed_checks": "PASS", "oidc_signature_and_nonce_checks": "PASS"}))
