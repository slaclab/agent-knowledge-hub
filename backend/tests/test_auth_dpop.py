"""Tests for the s3df-oauth2 DPoP path of get_current_user (todo/060).

The issuer's RSA key stands behind a patched JWKS client getter, as test_auth.py does for Dex:
PyJWKClient fetches with urllib, which respx does not intercept. An EC P-256 key signs the
proofs. get_current_user is synchronous and FastAPI runs it in a worker thread, so the tests run
it through anyio.to_thread, where the jti insert can reach the event loop.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import time
import uuid
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import anyio
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import HTTPException
from jwt.algorithms import ECAlgorithm
from starlette.requests import Request

from app import auth, dpop
from app.config import settings

ISSUER = "https://sdf-authnz-dev.slac.stanford.edu/oauth2"
JWKS = "https://sdf-authnz-dev.slac.stanford.edu/oauth2/jwks"
RESOURCE = "https://agent-knowledge-hub-dev.slac.stanford.edu/cli"
PATH = "/api/skills/summary"
HTU = RESOURCE + PATH


# ---------------------------------------------------------------------------
# Keys, tokens and proofs
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def issuer_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(scope="module")
def client_key():
    return ec.generate_private_key(ec.SECP256R1())


@pytest.fixture(scope="module")
def other_client_key():
    return ec.generate_private_key(ec.SECP256R1())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _public_jwk(key) -> dict:
    return ECAlgorithm.to_jwk(key.public_key(), as_dict=True)


def _jkt(key) -> str:
    """RFC 7638 thumbprint, computed here independently of app.dpop."""
    j = _public_jwk(key)
    members = json.dumps({k: j[k] for k in ("crv", "kty", "x", "y")}, separators=(",", ":"), sort_keys=True)
    return _b64(hashlib.sha256(members.encode()).digest())


def make_token(issuer_key, client_key, header: dict | None = None, **claims) -> str:
    now = int(time.time())
    payload = {
        "iss": ISSUER,
        "aud": RESOURCE,
        "sub": "alice",
        "client_id": "cogito-host",
        "scope": "access_as_user",
        "iat": now,
        "exp": now + 300,
        "cnf": {"jkt": _jkt(client_key)},
    }
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not None}
    hdr = {"typ": "at+jwt"}
    hdr.update(header or {})
    return jwt.encode(payload, issuer_key, algorithm="RS256", headers=hdr)


def make_proof(client_key, token: str, *, method: str = "GET", htu: str = HTU, header: dict | None = None,
               jwk: dict | None = None, alg: str = "ES256", signing_key=None, **claims) -> str:
    payload = {
        "jti": str(uuid.uuid4()),
        "htm": method,
        "htu": htu,
        "iat": int(time.time()),
        "ath": _b64(hashlib.sha256(token.encode()).digest()),
    }
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not None}
    hdr = {"typ": "dpop+jwt", "jwk": jwk if jwk is not None else _public_jwk(client_key)}
    hdr.update(header or {})
    return jwt.encode(payload, signing_key if signing_key is not None else client_key, algorithm=alg, headers=hdr)


def make_request(headers: list[tuple[str, str]], method: str = "GET", path: str = PATH) -> Request:
    return Request({
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
    })


def dpop_request(token: str, proof: str, **kw) -> Request:
    return make_request([("Authorization", f"DPoP {token}"), ("DPoP", proof)], **kw)


async def call(request: Request):
    return await anyio.to_thread.run_sync(auth.get_current_user, request)


async def refused(request: Request) -> HTTPException:
    with pytest.raises(HTTPException) as exc:
        await call(request)
    return exc.value


# ---------------------------------------------------------------------------
# Settings and JWKS
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def dpop_on(monkeypatch):
    monkeypatch.setattr(settings, "oauth2_issuer", ISSUER)
    monkeypatch.setattr(settings, "oauth2_jwks_uri", JWKS)
    monkeypatch.setattr(settings, "oauth2_resource", RESOURCE)
    monkeypatch.setattr(settings, "oauth2_client_ids", "cogito-host")
    monkeypatch.setattr(settings, "dpop_max_age_seconds", 60)
    monkeypatch.setattr(settings, "internal_api_secret", None)


@contextmanager
def issuer_jwks(issuer_key):
    client = MagicMock()
    signing_key = MagicMock()
    signing_key.key = issuer_key.public_key()
    client.get_signing_key_from_jwt.return_value = signing_key
    with patch("app.dpop._get_oauth2_jwks_client", return_value=client):
        yield client


@pytest.fixture
def jwks(issuer_key):
    with issuer_jwks(issuer_key) as client:
        yield client


# ---------------------------------------------------------------------------
# Acceptance criteria
# ---------------------------------------------------------------------------

async def test_ac1_valid_token_and_proof_authenticates_as_sub(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    user = await call(dpop_request(token, make_proof(client_key, token)))
    assert user.user_id == "alice"


async def test_ac1_admin_rights_follow_admin_users_like_dex(jwks, issuer_key, client_key, monkeypatch):
    monkeypatch.setattr(settings, "admin_users", "alice")
    token = make_token(issuer_key, client_key)
    user = await call(dpop_request(token, make_proof(client_key, token)))
    assert user.is_admin is True


async def test_ac2_replayed_proof_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token)
    await call(dpop_request(token, proof))
    exc = await refused(dpop_request(token, proof))
    assert exc.status_code == 401
    assert 'error="invalid_dpop_proof"' in exc.headers["WWW-Authenticate"]


async def test_ac3_token_for_another_resource_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key, aud="https://ai-api.slac.stanford.edu")
    exc = await refused(dpop_request(token, make_proof(client_key, token)))
    assert exc.status_code == 401
    assert 'error="invalid_token"' in exc.headers["WWW-Authenticate"]


async def test_ac3_audience_without_cli_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key, aud="https://agent-knowledge-hub-dev.slac.stanford.edu")
    assert (await refused(dpop_request(token, make_proof(client_key, token)))).status_code == 401


@pytest.mark.parametrize("htu", [
    RESOURCE + "/api/skills/other",
    "https://evil.example.com/cli" + PATH,
    "http://backend:8000" + PATH,
    "https://agent-knowledge-hub-dev.slac.stanford.edu" + PATH,
])
async def test_ac4_htu_for_another_uri_is_refused(jwks, issuer_key, client_key, htu):
    token = make_token(issuer_key, client_key)
    exc = await refused(dpop_request(token, make_proof(client_key, token, htu=htu)))
    assert exc.status_code == 401
    assert 'error="invalid_dpop_proof"' in exc.headers["WWW-Authenticate"]


@pytest.mark.parametrize("htu", [
    "https://Agent-Knowledge-Hub-Dev.SLAC.stanford.edu/cli" + PATH,
    "https://agent-knowledge-hub-dev.slac.stanford.edu:443/cli" + PATH,
    "HTTPS://agent-knowledge-hub-dev.slac.stanford.edu/cli" + PATH,
    HTU + "?limit=5",
    HTU + "#frag",
    "https://agent-knowledge-hub-dev.slac.stanford.edu/cli/api/./skills/summary",
    "https://agent-knowledge-hub-dev.slac.stanford.edu/cli/api/%73kills/summary",
])
async def test_ac4b_htu_equal_after_normalization_is_accepted(jwks, issuer_key, client_key, htu):
    token = make_token(issuer_key, client_key)
    user = await call(dpop_request(token, make_proof(client_key, token, htu=htu)))
    assert user.user_id == "alice"


async def test_ac5_htm_other_than_method_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    exc = await refused(dpop_request(token, make_proof(client_key, token, method="POST")))
    assert exc.status_code == 401


@pytest.mark.parametrize("offset", [-120, 120])
async def test_ac6_iat_outside_window_is_refused(jwks, issuer_key, client_key, offset):
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token, iat=int(time.time()) + offset)
    assert (await refused(dpop_request(token, proof))).status_code == 401


async def test_ac6_iat_inside_window_ahead_of_clock_is_accepted(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token, iat=int(time.time()) + 30)
    assert (await call(dpop_request(token, proof))).user_id == "alice"


async def test_ac7_proof_key_not_bound_to_token_is_refused(jwks, issuer_key, client_key, other_client_key):
    token = make_token(issuer_key, client_key)
    proof = make_proof(other_client_key, token)
    exc = await refused(dpop_request(token, proof))
    assert exc.status_code == 401


async def test_ac7_proof_signed_by_other_key_than_its_jwk_is_refused(jwks, issuer_key, client_key, other_client_key):
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token, signing_key=other_client_key)
    assert (await refused(dpop_request(token, proof))).status_code == 401


@pytest.mark.parametrize("claims", [
    {"ath": "wrong"},
    {"ath": None},
    {"jti": None},
    {"htm": None},
    {"htu": None},
    {"iat": None},
])
async def test_ac8_missing_or_wrong_proof_claims_are_refused(jwks, issuer_key, client_key, claims):
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token, **claims)
    assert (await refused(dpop_request(token, proof))).status_code == 401


async def test_ac9_alg_none_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    header = _b64(json.dumps({"typ": "dpop+jwt", "alg": "none", "jwk": _public_jwk(client_key)}).encode())
    body = _b64(json.dumps({"jti": "x", "htm": "GET", "htu": HTU, "iat": int(time.time()),
                            "ath": _b64(hashlib.sha256(token.encode()).digest())}).encode())
    assert (await refused(dpop_request(token, f"{header}.{body}."))).status_code == 401


async def test_ac9_hs256_proof_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    oct_jwk = {"kty": "oct", "k": _b64(b"k" * 32)}
    proof = make_proof(client_key, token, alg="HS256", signing_key=b"k" * 32, jwk=oct_jwk)
    assert (await refused(dpop_request(token, proof))).status_code == 401


async def test_ac9_jwk_with_private_member_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    private = ECAlgorithm.to_jwk(client_key, as_dict=True)
    assert "d" in private
    proof = make_proof(client_key, token, jwk=private)
    assert (await refused(dpop_request(token, proof))).status_code == 401


async def test_ac9_jwk_curve_not_matching_alg_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    p384 = ec.generate_private_key(ec.SECP384R1())
    proof = make_proof(p384, token, alg="ES384")
    assert (await refused(dpop_request(token, proof))).status_code == 401


async def test_ac10_bound_token_sent_as_bearer_is_refused_without_dex_lookup(issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    dex = MagicMock()
    with patch("app.auth._get_jwks_client", return_value=dex):
        exc = await refused(make_request([("Authorization", f"Bearer {token}")]))
    assert exc.status_code == 401
    assert exc.headers["WWW-Authenticate"] == 'Bearer error="invalid_token"'
    dex.get_signing_key_from_jwt.assert_not_called()


@pytest.mark.parametrize("typ", ["JWT", "dpop+jwt", None])
async def test_ac11_token_typ_other_than_at_jwt_is_refused(jwks, issuer_key, client_key, typ):
    token = make_token(issuer_key, client_key, header={"typ": typ})
    exc = await refused(dpop_request(token, make_proof(client_key, token)))
    assert exc.status_code == 401


async def test_ac11_application_at_jwt_typ_is_accepted(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key, header={"typ": "Application/AT+JWT"})
    assert (await call(dpop_request(token, make_proof(client_key, token)))).user_id == "alice"


@pytest.mark.parametrize("name,value", [
    ("oauth2_issuer", None),
    ("oauth2_jwks_uri", None),
    ("oauth2_resource", None),
    ("oauth2_jwks_uri", "http://sdf-authnz-dev.slac.stanford.edu/oauth2/jwks"),
    ("oauth2_resource", "http://agent-knowledge-hub-dev.slac.stanford.edu/cli"),
])
async def test_ac12_branch_off_refuses_dpop(jwks, issuer_key, client_key, monkeypatch, name, value):
    monkeypatch.setattr(settings, name, value)
    token = make_token(issuer_key, client_key)
    exc = await refused(dpop_request(token, make_proof(client_key, token)))
    assert exc.status_code == 401
    assert "DPoP" not in exc.headers["WWW-Authenticate"]


async def test_ac14_no_token_or_proof_in_logs(jwks, issuer_key, client_key, caplog):
    caplog.set_level(logging.DEBUG)
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token)
    await call(dpop_request(token, proof))
    bad_proof = make_proof(client_key, token, htm="POST")
    await refused(dpop_request(token, bad_proof))
    bad_token = make_token(issuer_key, client_key, aud="https://other")
    await refused(dpop_request(bad_token, make_proof(client_key, bad_token)))
    text = caplog.text
    for secret in (token, proof, bad_proof, bad_token):
        for part in secret.split("."):
            if part:
                assert part not in text


async def test_ac15_client_not_allowed_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key, client_id="someone-else")
    assert (await refused(dpop_request(token, make_proof(client_key, token)))).status_code == 401


async def test_ac16_jwks_unreachable_answers_503(issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    client = MagicMock()
    client.get_signing_key_from_jwt.side_effect = jwt.PyJWKClientConnectionError("down")
    with patch("app.dpop._get_oauth2_jwks_client", return_value=client):
        exc = await refused(dpop_request(token, make_proof(client_key, token)))
    assert exc.status_code == 503


async def test_ac16_jti_insert_failure_answers_503(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    with patch("app.dpop._record_jti", side_effect=RuntimeError("mongo down")):
        exc = await refused(dpop_request(token, make_proof(client_key, token)))
    assert exc.status_code == 503


async def test_ac17_challenges(jwks, issuer_key, client_key):
    none = await refused(make_request([]))
    assert none.headers["WWW-Authenticate"] == 'Bearer, DPoP algs="ES256"'

    bad = make_token(issuer_key, client_key, aud="https://other")
    t = await refused(dpop_request(bad, make_proof(client_key, bad)))
    assert t.headers["WWW-Authenticate"] == 'DPoP error="invalid_token", algs="ES256"'

    good = make_token(issuer_key, client_key)
    p = await refused(dpop_request(good, make_proof(client_key, good, htm="POST")))
    assert p.headers["WWW-Authenticate"] == 'DPoP error="invalid_dpop_proof", algs="ES256"'


async def test_ac17_no_credentials_with_branch_off_names_bearer_only(monkeypatch):
    monkeypatch.setattr(settings, "oauth2_issuer", None)
    exc = await refused(make_request([]))
    assert exc.headers["WWW-Authenticate"] == "Bearer"


async def test_ac18_second_call_in_one_request_reuses_the_user(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    request = dpop_request(token, make_proof(client_key, token))
    with patch("app.dpop._record_jti", wraps=dpop._record_jti) as record:
        first = await call(request)
        second = await anyio.to_thread.run_sync(auth.get_optional_user, request)
    assert second == first
    assert record.call_count == 1


@pytest.mark.parametrize("scheme", ["dpop", "DPOP"])
async def test_ac19_scheme_is_case_insensitive(jwks, issuer_key, client_key, scheme):
    token = make_token(issuer_key, client_key)
    request = make_request([("Authorization", f"{scheme} {token}"), ("DPoP", make_proof(client_key, token))])
    assert (await call(request)).user_id == "alice"


async def test_ac19_two_dpop_headers_are_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    request = make_request([("Authorization", f"DPoP {token}"),
                            ("DPoP", make_proof(client_key, token)), ("DPoP", make_proof(client_key, token))])
    assert (await refused(request)).status_code == 401


async def test_ac19_dpop_header_with_comma_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token)
    request = make_request([("Authorization", f"DPoP {token}"), ("DPoP", f"{proof},{proof}")])
    assert (await refused(request)).status_code == 401


async def test_missing_dpop_header_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    exc = await refused(make_request([("Authorization", f"DPoP {token}")]))
    assert exc.status_code == 401


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------

def test_thumbprint_matches_rfc_9449_example():
    # RFC 9449 Figure 3 proof key, whose thumbprint §6.1 binds as cnf.jkt.
    jwk = {"kty": "EC", "x": "l8tFrhx-34tV3hRICRDY9zCkDlpBhF42UQUfWVAWBFs",
           "y": "9VE4jf_Ok_o64zbTTlcuNJajHmt6v9TDVrU0CdvGRDA", "crv": "P-256"}
    assert dpop.jwk_thumbprint(jwk) == "0ZcOCORZNYy-DWpqq30jZyJGHTN0d2HglBV3uiguA4I"


@pytest.mark.parametrize("a,b", [
    ("https://H.example/a/b", "https://h.example/a/b"),
    ("https://h.example:443/a", "https://h.example/a"),
    ("https://h.example/a/./b/../c", "https://h.example/a/c"),
    ("https://h.example/%7euser", "https://h.example/~user"),
    ("https://h.example/a%2fb", "https://h.example/a%2Fb"),
    ("https://h.example/a?q=1#f", "https://h.example/a"),
])
def test_normalize_uri(a, b):
    assert dpop.normalize_uri(a) == dpop.normalize_uri(b)


def test_normalize_uri_keeps_encoded_slash_distinct():
    assert dpop.normalize_uri("https://h.example/a%2Fb") != dpop.normalize_uri("https://h.example/a/b")


def test_jti_index_spec():
    from app.models.dpop_jti import DpopProofJti
    indexes = {tuple(k for k, _ in m.document["key"].items()): m.document for m in DpopProofJti.Settings.indexes}
    assert indexes[("jti",)].get("unique") is True
    assert indexes[("expires_at",)].get("expireAfterSeconds") == 0


def test_debug_header_dump_redacts_dpop(caplog):
    caplog.set_level(logging.DEBUG, logger="app.auth")
    with pytest.raises(HTTPException):
        auth.get_current_user(make_request([("DPoP", "secret-proof-value")]))
    assert "secret-proof-value" not in caplog.text


# ---------------------------------------------------------------------------
# Security review of 4cb603c
# ---------------------------------------------------------------------------

def _unsigned_proof(client_key, token: str, iat_literal: str) -> str:
    """A proof whose iat is a raw JSON literal; the signature is junk, which these checks precede."""
    header = _b64(json.dumps({"typ": "dpop+jwt", "alg": "ES256", "jwk": _public_jwk(client_key)}).encode())
    body = ('{"jti":"x","htm":"GET","htu":"%s","iat":%s,"ath":"%s"}'
            % (HTU, iat_literal, _b64(hashlib.sha256(token.encode()).digest())))
    return f"{header}.{_b64(body.encode())}.{_b64(b'sig')}"


@pytest.mark.parametrize("iat_literal", ["1" + "0" * 400, "NaN", "Infinity", "-Infinity"])
async def test_iat_huge_or_not_finite_is_refused_not_500(jwks, issuer_key, client_key, iat_literal):
    token = make_token(issuer_key, client_key)
    exc = await refused(dpop_request(token, _unsigned_proof(client_key, token, iat_literal)))
    assert exc.status_code == 401


async def test_request_path_with_dot_segments_is_refused(jwks, issuer_key, client_key):
    # The route allow-list already refuses every decoded path with dot segments; this exercises the
    # htu check alone, with a raw path that normalizes to an allowed route.
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token)
    request = dpop_request(token, proof)
    request.scope["raw_path"] = b"/api/skills/x/%2E%2E/summary"
    exc = await refused(request)
    assert exc.status_code == 401
    assert 'error="invalid_dpop_proof"' in exc.headers["WWW-Authenticate"]


async def test_decoded_path_with_dot_segments_is_refused_by_route(jwks, issuer_key, client_key):
    path = "/api/skills/b/../summary"
    token = make_token(issuer_key, client_key)
    exc = await refused(dpop_request(token, make_proof(client_key, token, htu=RESOURCE + path), path=path))
    assert exc.status_code == 403


async def test_jti_entry_outlives_the_acceptance_window(jwks, issuer_key, client_key):
    from datetime import datetime, timezone
    from app.models.dpop_jti import DpopProofJti

    token = make_token(issuer_key, client_key)
    iat = int(time.time()) - 30
    await call(dpop_request(token, make_proof(client_key, token, iat=iat)))
    entry = await DpopProofJti.find_one()
    expires = entry.expires_at.replace(tzinfo=timezone.utc) if entry.expires_at.tzinfo is None else entry.expires_at
    # Accepted until now + window by this replica's clock, so the entry lives past that, with a margin.
    assert expires.timestamp() >= time.time() + settings.dpop_max_age_seconds + 30


async def test_access_token_outside_jws_charset_is_refused(jwks, issuer_key, client_key):
    token = make_token(issuer_key, client_key)
    request = make_request([("Authorization", f"DPoP {token}!"), ("DPoP", make_proof(client_key, token + "!"))])
    exc = await refused(request)
    assert exc.status_code == 401
    assert 'error="invalid_token"' in exc.headers["WWW-Authenticate"]


# ---------------------------------------------------------------------------
# AC-20: DPoP principals reach only the client's six routes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("method,path", [
    ("GET", "/api/skills/summary"),
    ("GET", "/api/skills/ami-graph-builder"),
    ("GET", "/api/skillsets/lcls-tools"),
    ("POST", "/api/skills"),
    ("POST", "/api/skills/ami-graph-builder/rate"),
    ("POST", "/api/me/installs/ami-graph-builder"),
])
def test_ac20_client_routes_are_allowed(method, path):
    assert dpop.route_allowed(method, path)


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/admin/flags"),
    ("DELETE", "/api/skills/x"),
    ("PUT", "/api/skills/x"),
    ("GET", "/api/skills"),
    ("GET", "/api/skills/x/files/SKILL.md"),
    ("POST", "/api/skillsets"),
    ("GET", "/api/skills/Upper"),
    ("GET", "/api/skills/a%2Fb"),
    ("POST", "/api/skills/"),
    ("GET", "/api/me/installs"),
    ("GET", "/health"),
])
def test_ac20_other_routes_are_not_allowed(method, path):
    assert not dpop.route_allowed(method, path)


async def test_ac20_dpop_on_other_route_is_403_without_jwks_lookup(jwks, issuer_key, client_key):
    path = "/api/admin/flags"
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token, htu=RESOURCE + path)
    exc = await refused(dpop_request(token, proof, path=path))
    assert exc.status_code == 403
    assert exc.headers["WWW-Authenticate"] == 'DPoP error="insufficient_scope", algs="ES256"'
    jwks.get_signing_key_from_jwt.assert_not_called()


async def test_ac20_dpop_on_client_post_route_is_accepted(jwks, issuer_key, client_key):
    path = "/api/skills/ami-graph-builder/rate"
    token = make_token(issuer_key, client_key)
    proof = make_proof(client_key, token, method="POST", htu=RESOURCE + path)
    user = await call(dpop_request(token, proof, method="POST", path=path))
    assert user.user_id == "alice"
