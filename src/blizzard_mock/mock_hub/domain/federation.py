"""The sign-in tokens the mock hub mints for a runner's or host's callback — RS256 under one key per process.

The real hub mints a token at ``authorize`` for a member it signs in; the mock models no members, so a test asks for
one directly (``POST /_seed/sign-in-token``) and posts it to the runner's callback itself. The key is made at the first
mint, and ``GET /api/auth/jwks.json`` publishes it from then on while sign-in is offered; before any mint the key set
stays empty, as it always was.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timedelta

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from pydantic import BaseModel, ConfigDict, Field

KEY_ID = "mock-hub-sign-in"
#: As the real hub's: a token lives 60 seconds.
TOKEN_SECONDS = 60


class SignInTokenSpec(BaseModel):
    """The claims of one token: the runner or host id it is for, and the person it signs in."""

    model_config = ConfigDict(extra="forbid")

    aud: str
    sub: str
    username: str
    role: str = "guest"
    verbs: list[str] | None = Field(default_factory=lambda: ["fleet:view"])


class SignInKeys:
    """The process's one signing key, made at the first mint."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._key: rsa.RSAPrivateKey | None = None

    def jwks(self) -> list[dict[str, object]]:
        """The published keys: none before the first mint."""
        with self._lock:
            key = self._key
        if key is None:
            return []
        jwk = json.loads(RSAAlgorithm.to_jwk(key.public_key()))
        return [{**jwk, "kid": KEY_ID, "alg": "RS256", "use": "sig"}]

    def mint(self, spec: SignInTokenSpec, *, now: datetime) -> str:
        with self._lock:
            if self._key is None:
                self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            key = self._key
        claims: dict[str, object] = {
            "sub": spec.sub,
            "username": spec.username,
            "role": spec.role,
            "aud": spec.aud,
            "jti": uuid.uuid4().hex,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=TOKEN_SECONDS)).timestamp()),
        }
        if spec.verbs is not None:
            claims["verbs"] = spec.verbs
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": KEY_ID})
