"""Verify s3df-oauth2 access tokens bound with DPoP (RFC 9449), for the /cli API (todo/060).

Nothing in front of /cli checks tokens, so this module checks both the access token (FR-2) and the
DPoP proof (FR-3), and records each proof's `jti` in MongoDB so that no replica accepts it twice
(FR-4). `verify_dpop` runs in FastAPI's worker thread, because `get_current_user` is synchronous
and PyJWKClient fetches with blocking urllib; only the `jti` insert goes back to the event loop.

Refusals raise `Refused`, which names the class of failure for the WWW-Authenticate challenge and
the failed check for the log. Neither ever carries the token, the proof, or PyJWT exception text.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import math
import re
import string
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import anyio.from_thread
import jwt
from jwt import PyJWK, PyJWKClient
from jwt.exceptions import ExpiredSignatureError, PyJWKClientConnectionError, PyJWTError
from pymongo.errors import DuplicateKeyError

from app.config import settings

logger = logging.getLogger(__name__)

# The cogito-host signer signs proofs with ES256 only (todo/060 Measured facts › Proof as signed).
PROOF_ALGORITHMS = ("ES256",)
_PROOF_KEY_TYPES = {"ES256": ("EC", "P-256")}
_THUMBPRINT_MEMBERS = {"EC": ("crv", "kty", "x", "y")}  # RFC 7638 §3.2
_PRIVATE_MEMBERS = frozenset({"d", "p", "q", "dp", "dq", "qi", "oth", "k"})
_REQUIRED_PROOF_CLAIMS = ("jti", "htm", "htu", "iat", "ath")
_TOKEN_TYPES = frozenset({"at+jwt", "application/at+jwt"})  # RFC 9068 §4
_JWS = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")
_B64_SHA256 = re.compile(r"[A-Za-z0-9_-]{43}")
_USERNAME = re.compile(r"[a-zA-Z0-9._\-@]{1,128}")
_UNRESERVED = frozenset(string.ascii_letters + string.digits + "-._~")

INVALID_TOKEN = "invalid_token"
INVALID_PROOF = "invalid_dpop_proof"
INSUFFICIENT_SCOPE = "insufficient_scope"

# The only requests a DPoP principal may make: the route table of skill/hub-request.sh, as the
# backend sees it after the HTTPRoute removes /cli (todo/060 AC-20). A slug is one lowercase segment.
_SLUG = r"[a-z0-9-]+"
_CLIENT_ROUTES = tuple((method, re.compile(pattern)) for method, pattern in (
    ("GET", r"/api/skills/summary"),
    ("GET", rf"/api/skills/{_SLUG}"),
    ("GET", rf"/api/skillsets/{_SLUG}"),
    ("POST", r"/api/skills"),
    ("POST", rf"/api/skills/{_SLUG}/rate"),
    ("POST", rf"/api/me/installs/{_SLUG}"),
))


def route_allowed(method: str, path: str) -> bool:
    return any(method == m and pattern.fullmatch(path) for m, pattern in _CLIENT_ROUTES)


class Refused(Exception):
    """A request the DPoP branch refuses. `error` is None for a 503."""

    def __init__(self, error: str | None, reason: str, status: int = 401) -> None:
        super().__init__(reason)
        self.error = error
        self.reason = reason
        self.status = status


def is_jws_compact(value: str) -> bool:
    return _JWS.fullmatch(value) is not None


def _token_refused(reason: str) -> Refused:
    return Refused(INVALID_TOKEN, reason)


def _proof_refused(reason: str) -> Refused:
    return Refused(INVALID_PROOF, reason)


_jwks_client: PyJWKClient | None = None
_jwks_client_uri: str | None = None


def _get_oauth2_jwks_client() -> PyJWKClient:
    global _jwks_client, _jwks_client_uri
    if _jwks_client is None or _jwks_client_uri != settings.oauth2_jwks_uri:
        _jwks_client = PyJWKClient(settings.oauth2_jwks_uri, cache_keys=True, timeout=5)
        _jwks_client_uri = settings.oauth2_jwks_uri
    return _jwks_client


def _b64url_sha256(data: bytes) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def jwk_thumbprint(jwk: dict) -> str:
    """RFC 7638 SHA-256 thumbprint, base64url without padding. Raises ValueError on a bad key."""
    members = _THUMBPRINT_MEMBERS.get(jwk.get("kty"))
    if members is None or not all(isinstance(jwk.get(m), str) for m in members):
        raise ValueError("unsupported jwk")
    canonical = json.dumps({m: jwk[m] for m in members}, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return _b64url_sha256(canonical.encode())


def _remove_dot_segments(path: str) -> str:
    """RFC 3986 §5.2.4."""
    out: list[str] = []
    while path:
        if path.startswith("../"):
            path = path[3:]
        elif path.startswith("./"):
            path = path[2:]
        elif path.startswith("/./"):
            path = "/" + path[3:]
        elif path == "/.":
            path = "/"
        elif path.startswith("/../"):
            path = "/" + path[4:]
            if out:
                out.pop()
        elif path == "/..":
            path = "/"
            if out:
                out.pop()
        elif path in (".", ".."):
            path = ""
        else:
            end = path.find("/", 1) if path.startswith("/") else path.find("/")
            end = len(path) if end == -1 else end
            out.append(path[:end])
            path = path[end:]
    return "".join(out)


def _normalize_percent(path: str) -> str:
    """RFC 3986 §6.2.2.1-6.2.2.2: uppercase escapes, decode unreserved characters."""
    def fix(match: re.Match) -> str:
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else "%" + match.group(1).upper()

    return re.sub(r"%([0-9A-Fa-f]{2})", fix, path)


def normalize_uri(uri: str) -> str:
    """RFC 3986 §6.2.2-6.2.3 normalization, without query and fragment (RFC 9449 §4.3).

    Raises ValueError for a URI that is not an absolute http(s) URI or that carries userinfo.
    """
    parts = urlsplit(uri)
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http") or not parts.hostname or parts.username is not None:
        raise ValueError("not an absolute http(s) URI")
    port = parts.port
    default = {"https": 443, "http": 80}[scheme]
    netloc = parts.hostname if port in (None, default) else f"{parts.hostname}:{port}"
    path = _remove_dot_segments(_normalize_percent(parts.path)) or "/"
    return f"{scheme}://{netloc}{path}"


def _expected_htu(request) -> str:
    """The public URI of this request: the configured resource plus the path the backend received.

    The HTTPRoute removes `/cli`, which the resource already ends with, and the backend sees an
    internal host, so the request's own scheme and host are never used. The raw path keeps the
    client's percent-encoding; `request.url.path` is decoded.
    """
    raw = request.scope.get("raw_path")
    path = raw.decode("ascii") if raw is not None else quote(request.scope["path"])
    # The router does not remove dot segments, so a path with them would route elsewhere than the
    # normalized URI the proof was compared against.
    decoded = _normalize_percent(path)
    if _remove_dot_segments(decoded) != decoded:
        raise ValueError("request path has dot segments")
    return settings.oauth2_resource + path


def _verify_access_token(token: str) -> tuple[str, str]:
    """FR-2. Returns (sub, cnf.jkt)."""
    try:
        header = jwt.get_unverified_header(token)
    except PyJWTError:
        raise _token_refused("malformed_token")
    typ = header.get("typ")
    if not isinstance(typ, str) or typ.lower() not in _TOKEN_TYPES:
        raise _token_refused("token_typ")
    if header.get("alg") != "RS256":
        raise _token_refused("token_alg")
    try:
        signing_key = _get_oauth2_jwks_client().get_signing_key_from_jwt(token)
    except PyJWKClientConnectionError:
        raise Refused(None, "jwks_unavailable", status=503)
    except PyJWTError:
        raise _token_refused("unknown_key")
    try:
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=settings.oauth2_issuer,
            audience=settings.oauth2_resource,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except ExpiredSignatureError:
        raise _token_refused("token_expired")
    except PyJWTError as exc:
        raise _token_refused(f"token_{type(exc).__name__}")
    cnf = claims.get("cnf")
    jkt = cnf.get("jkt") if isinstance(cnf, dict) else None
    if not isinstance(jkt, str) or not _B64_SHA256.fullmatch(jkt):
        raise _token_refused("token_cnf")
    client_id = claims.get("client_id")
    if not isinstance(client_id, str) or client_id not in settings.oauth2_client_id_set:
        raise _token_refused("client_not_allowed")
    sub = claims.get("sub")
    sub = sub.strip() if isinstance(sub, str) else ""
    if not _USERNAME.fullmatch(sub):
        raise _token_refused("token_sub")
    return sub, jkt


async def _record_jti(jti: str, expires_at: datetime) -> None:
    from app.models.dpop_jti import DpopProofJti

    await DpopProofJti(jti=jti, expires_at=expires_at).insert()


# Kept past the acceptance window, so a MongoDB clock ahead of a replica's cannot delete an entry
# while that replica still accepts the proof.
_JTI_RETENTION_MARGIN_SECONDS = 60


def _check_jti_unused(jti: str, iat: float) -> None:
    """FR-4: insert the jti; a duplicate is a replay. Any other failure refuses with 503."""
    accepted_until = max(iat, time.time()) + settings.dpop_max_age_seconds
    expires_at = datetime.fromtimestamp(accepted_until + _JTI_RETENTION_MARGIN_SECONDS, tz=timezone.utc)
    try:
        anyio.from_thread.run(_record_jti, jti, expires_at)
    except DuplicateKeyError:
        raise _proof_refused("replayed_jti")
    except Exception as exc:
        logger.error("DPoP jti insert failed: %s", type(exc).__name__)
        raise Refused(None, "jti_store_unavailable", status=503)


def verify_dpop(request, token: str) -> str:
    """Verify `Authorization: DPoP <token>` and its proof; return the user id (`sub`)."""
    # Checked first: it needs no network, and a refused route spends no jti.
    if not route_allowed(request.method, request.scope["path"]):
        raise Refused(INSUFFICIENT_SCOPE, "route_not_allowed", status=403)
    proofs = request.headers.getlist("dpop")
    if len(proofs) != 1 or "," in proofs[0]:
        raise _proof_refused("proof_count")
    proof = proofs[0].strip()
    if not _JWS.fullmatch(proof):
        raise _proof_refused("malformed_proof")
    try:
        header = jwt.get_unverified_header(proof)
        claims = jwt.decode(proof, options={"verify_signature": False})
    except PyJWTError:
        raise _proof_refused("malformed_proof")

    # Proof header and key shape.
    typ = header.get("typ")
    if not isinstance(typ, str) or typ.lower() != "dpop+jwt":
        raise _proof_refused("proof_typ")
    alg = header.get("alg")
    if alg not in PROOF_ALGORITHMS:
        raise _proof_refused("proof_alg")
    jwk = header.get("jwk")
    if not isinstance(jwk, dict) or _PRIVATE_MEMBERS & jwk.keys():
        raise _proof_refused("proof_jwk")
    if (jwk.get("kty"), jwk.get("crv")) != _PROOF_KEY_TYPES[alg]:
        raise _proof_refused("proof_jwk_type")

    # Claims that need no network: htm, htu, iat, ath.
    if any(name not in claims for name in _REQUIRED_PROOF_CLAIMS):
        raise _proof_refused("proof_claim_missing")
    jti, htm, htu, iat, ath = (claims[name] for name in _REQUIRED_PROOF_CLAIMS)
    if not isinstance(jti, str) or not 1 <= len(jti) <= 128:
        raise _proof_refused("proof_jti")
    if htm != request.method:
        raise _proof_refused("proof_htm")
    try:
        if not isinstance(htu, str) or normalize_uri(htu) != normalize_uri(_expected_htu(request)):
            raise _proof_refused("proof_htu")
    except (ValueError, UnicodeDecodeError):
        raise _proof_refused("proof_htu")
    if isinstance(iat, bool) or not isinstance(iat, (int, float)):
        raise _proof_refused("proof_iat")
    try:
        iat = float(iat)
    except OverflowError:
        raise _proof_refused("proof_iat")
    if not math.isfinite(iat):
        raise _proof_refused("proof_iat")
    if abs(time.time() - iat) > settings.dpop_max_age_seconds:
        raise _proof_refused("proof_iat_window")
    if not isinstance(ath, str) or not hmac.compare_digest(ath, _b64url_sha256(token.encode())):
        raise _proof_refused("proof_ath")

    # The access token: the first network use.
    sub, jkt = _verify_access_token(token)

    # The key binding, then the proof's own signature.
    try:
        thumbprint = jwk_thumbprint(jwk)
    except ValueError:
        raise _proof_refused("proof_jwk")
    if not hmac.compare_digest(thumbprint, jkt):
        raise _proof_refused("proof_key_not_bound")
    try:
        key = PyJWK(jwk, algorithm=alg).key
        jwt.decode(proof, key, algorithms=[alg], options={"verify_iat": False, "verify_exp": False,
                                                          "verify_nbf": False, "verify_aud": False,
                                                          "verify_iss": False})
    except PyJWTError:
        raise _proof_refused("proof_signature")

    _check_jti_unused(jti, iat)
    return sub


if settings.dpop_disabled_reason:
    logger.info("DPoP branch off: %s", settings.dpop_disabled_reason)
else:
    logger.info("DPoP branch on: issuer=%s resource=%s", settings.oauth2_issuer, settings.oauth2_resource)
