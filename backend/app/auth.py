from __future__ import annotations

import hmac
import logging
import re
from dataclasses import dataclass

import jwt as pyjwt
from jwt import PyJWKClient
from jwt.exceptions import ExpiredSignatureError, PyJWTError

from fastapi import Depends, HTTPException, Request, status

from app import dpop
from app.config import settings

logger = logging.getLogger(__name__)

# Module-level JWKS client — lazy-initialised on first Bearer request.
# Keys are cached in memory; PyJWKClient re-fetches automatically when it
# encounters a kid it doesn't recognise (i.e. after a Dex key rotation).
_jwks_client: PyJWKClient | None = None


def _get_jwks_client() -> PyJWKClient:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = PyJWKClient(settings.jwt_jwks_uri, cache_keys=True)
    return _jwks_client


# RFC 9110 §15.5.2: every 401 carries a challenge (todo/060 FR-6).
_BEARER_INVALID = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


def _no_credentials_challenge() -> dict[str, str]:
    if settings.dpop_disabled_reason:
        return {"WWW-Authenticate": "Bearer"}
    algs = " ".join(dpop.PROOF_ALGORITHMS)
    return {"WWW-Authenticate": f'Bearer, DPoP algs="{algs}"'}


def _dpop_challenge(error: str) -> dict[str, str]:
    algs = " ".join(dpop.PROOF_ALGORITHMS)
    return {"WWW-Authenticate": f'DPoP error="{error}", algs="{algs}"'}


@dataclass
class User:
    user_id: str
    is_admin: bool = False


def _validate_slac_jwt(token: str) -> str:
    """Validate a SLAC RS256 JWT via JWKS and return the ``name`` claim as user_id.

    The signing key is fetched from ``settings.jwt_jwks_uri`` on first use and
    cached in memory. If Dex rotates its signing key, PyJWKClient re-fetches
    automatically when it encounters an unknown ``kid``.

    Raises:
        HTTPException(401): bad signature, expired, wrong issuer/audience,
            missing/invalid ``name`` claim, or JWKS fetch failure.
    """
    try:
        client = _get_jwks_client()
        signing_key = client.get_signing_key_from_jwt(token)
    except Exception as exc:
        # Covers: PyJWKClientConnectionError, PyJWKSetError, DecodeError (malformed token)
        logger.warning("JWKS key fetch / token decode failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers=_BEARER_INVALID,
        )

    try:
        payload = pyjwt.decode(
            token,
            signing_key.key,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["exp", "iss", "name"]},
        )
    except ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token expired. Re-run 's3df login' to refresh your session.",
            headers=_BEARER_INVALID,
        )
    except PyJWTError as exc:
        logger.debug("JWT validation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers=_BEARER_INVALID,
        )

    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="JWT missing valid 'name' claim",
            headers=_BEARER_INVALID,
        )
    return name.strip()


def get_current_user(request: Request) -> User:
    """FastAPI dependency — extracts identity from Bearer JWT or Next.js proxy secret."""
    # DEBUG: log all incoming headers (mask secrets)
    safe_headers = {
        k: ("[REDACTED]" if k.lower() in ("x-internal-secret", "authorization", "dpop") else v)
        for k, v in request.headers.items()
    }
    logger.debug("AUTH get_current_user headers: %s", safe_headers)

    # A DPoP user verified earlier in this request: its proof's jti is already spent (todo/060 FR-1).
    cached = getattr(request.state, "dpop_user", None)
    if cached is not None:
        return cached

    # Path 1 (VouchProxy headers) is intentionally removed — see ADR-P10.

    # Path 2: Next.js proxy — requires matching internal secret
    # X-Forwarded-User is only trusted after the secret check passes.
    # If internal_api_secret is not configured (None), this path is disabled entirely.
    if settings.internal_api_secret is not None:
        incoming_secret = request.headers.get("X-Internal-Secret", "")
        secret_match = hmac.compare_digest(incoming_secret, settings.internal_api_secret)
        forwarded_user = request.headers.get("X-Forwarded-User", "")
        logger.debug(
            "AUTH path2 check: secret_present=%s secret_match=%s forwarded_user=%r",
            bool(incoming_secret),
            secret_match,
            forwarded_user,
        )
        if secret_match:
            if forwarded_user:
                if not re.match(r"^[a-zA-Z0-9._\-@]{1,128}$", forwarded_user):
                    logger.warning("AUTH path2 X-Forwarded-User has invalid format: %r", forwarded_user[:64])
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Authentication required",
                        headers=_no_credentials_challenge(),
                    )
                logger.debug("AUTH path=2 (internal secret) user=%s", forwarded_user)
                user = User(
                    user_id=forwarded_user,
                    is_admin=forwarded_user in settings.admin_user_set,
                )
                request.state.user = user
                return user
            else:
                # Header names only: the values include X-Internal-Secret itself.
                logger.warning(
                    "AUTH path2 secret matched but X-Forwarded-User is empty — "
                    "frontend did not inject the user header. Received X- headers: %s",
                    sorted(k.lower() for k in request.headers.keys() if k.lower().startswith("x-")),
                )
    else:
        logger.debug("AUTH path2 disabled: internal_api_secret not configured")

    # Path 3: Bearer JWT — CLI tools with a SLAC-issued token from ~/.s3df-access-token
    auth_header = request.headers.get("Authorization", "")
    logger.debug("AUTH path3 check: auth_header_present=%s", bool(auth_header))
    scheme = auth_header.partition(" ")[0].lower()  # RFC 9110 §11.1: scheme names are case-insensitive

    # Path 4: DPoP — an s3df-oauth2 access token bound to a key, from a Cogito session (todo/060).
    if scheme == "dpop" and not settings.dpop_disabled_reason:
        return _authenticate_dpop(request, auth_header)

    if scheme == "bearer":
        token = auth_header[7:].strip()  # len("Bearer ") == 7; strip whitespace/newlines
        if token and _is_s3df_oauth2_token(token):
            # RFC 9449 §7.2: a DPoP-bound token is never accepted as a bearer token.
            logger.info("AUTH path3 refused: s3df-oauth2 token sent as Bearer")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired token",
                headers=_BEARER_INVALID,
            )
        if token:
            logger.debug("AUTH path=3 (Bearer JWT) attempting validation")
            user_id = _validate_slac_jwt(token)
            user = User(user_id=user_id, is_admin=user_id in settings.admin_user_set)
            request.state.user = user
            return user

    logger.warning(
        "AUTH no path matched — returning 401. "
        "internal_api_secret_configured=%s incoming_secret_present=%s "
        "x_forwarded_user=%r auth_header_present=%s",
        settings.internal_api_secret is not None,
        bool(request.headers.get("X-Internal-Secret", "")),
        request.headers.get("X-Forwarded-User", ""),
        bool(request.headers.get("Authorization", "")),
    )
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers=_no_credentials_challenge(),
    )


def _is_s3df_oauth2_token(token: str) -> bool:
    """True when the DPoP branch is on and the token's unverified `iss` is the s3df-oauth2 issuer."""
    if settings.dpop_disabled_reason:
        return False
    try:
        claims = pyjwt.decode(token, options={"verify_signature": False})
    except PyJWTError:
        return False
    return claims.get("iss") == settings.oauth2_issuer


def _authenticate_dpop(request: Request, auth_header: str) -> User:
    parts = auth_header.split()
    try:
        if len(parts) != 2 or not dpop.is_jws_compact(parts[1]):
            raise dpop.Refused(dpop.INVALID_TOKEN, "authorization_shape")
        user_id = dpop.verify_dpop(request, parts[1])
    except dpop.Refused as refusal:
        logger.info("AUTH path4 DPoP refused: %s", refusal.reason)
        if refusal.status == 503:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Sign-in check unavailable; try again shortly",
            )
        if refusal.status == 403:
            # RFC 6750 §3.1: a credential this route does not accept.
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This sign-in cannot use this route",
                headers=_dpop_challenge(refusal.error),
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers=_dpop_challenge(refusal.error),
        )
    logger.debug("AUTH path=4 (DPoP) user=%s", user_id)
    user = User(user_id=user_id, is_admin=user_id in settings.admin_user_set)
    request.state.user = user
    request.state.dpop_user = user
    return user


def user_id_key_func(request: Request) -> str:
    """slowapi key_func that returns the authenticated user_id.

    Falls back to remote address for unauthenticated requests (rate-limit
    middleware runs before auth dependencies resolve).
    """
    user = getattr(request.state, "user", None)
    if user is not None:
        return f"user:{user.user_id}"
    from slowapi.util import get_remote_address
    return get_remote_address(request)


def get_optional_user(request: Request) -> User | None:
    """FastAPI dependency — returns User if authenticated, None otherwise."""
    try:
        return get_current_user(request)
    except HTTPException:
        return None


def require_admin(user: User = Depends(get_current_user)) -> User:
    """FastAPI dependency — requires the caller to have admin rights.

    Embeds get_current_user so this can be used at router level (Depends(require_admin))
    without repeating user: User = Depends(get_current_user) on each endpoint.
    Per-endpoint usage in labels.py still works (backward-compatible).
    """
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user
