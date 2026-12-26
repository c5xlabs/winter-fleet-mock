"""``POST /_seed/sign-in-token`` mints a token a runner's callback verifies against the mock's published key set."""

from __future__ import annotations

import jwt
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from blizzard_mock.mock_hub.app import create_app

_JWKS = "/api/auth/jwks.json"
_SPEC = {"aud": "hs_host", "sub": "usr_1", "username": "alice"}


def test_the_key_set_stays_empty_until_a_token_is_minted() -> None:
    client = TestClient(create_app())
    client.post("/_levers/idp_offered", json={})
    assert client.get(_JWKS).json() == {"keys": []}


def test_a_minted_token_verifies_against_the_published_key() -> None:
    client = TestClient(create_app())
    client.post("/_levers/idp_offered", json={})
    minted = client.post("/_seed/sign-in-token", json={**_SPEC, "role": "contributor"})
    assert minted.status_code == 201
    token = minted.json()["token"]
    [jwk] = client.get(_JWKS).json()["keys"]
    assert jwt.get_unverified_header(token)["kid"] == jwk["kid"]
    claims = jwt.decode(token, RSAAlgorithm.from_jwk(jwk), algorithms=["RS256"], audience="hs_host")  # pyright: ignore[reportArgumentType] -- from_jwk answers a public key here
    assert (claims["sub"], claims["username"], claims["role"], claims["verbs"]) == (
        "usr_1",
        "alice",
        "contributor",
        ["fleet:view"],
    )
    assert claims["exp"] - claims["iat"] == 60


def test_a_token_without_verbs_carries_none() -> None:
    client = TestClient(create_app())
    token = client.post("/_seed/sign-in-token", json={**_SPEC, "verbs": None}).json()["token"]
    assert "verbs" not in jwt.decode(token, options={"verify_signature": False})
