from __future__ import annotations

from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mongo_uri: str = "mongodb://localhost:27017/agent-skills"
    github_api_url: str = "https://api.github.com"
    github_token: Optional[str] = None

    # Comma-separated list of SLAC usernames with admin rights
    admin_users: str = ""

    # GitHub App credentials (optional; enables private/internal repo support)
    github_app_id: Optional[str] = None
    github_app_private_key: Optional[str] = None

    # Comma-separated GitHub orgs known to be private (skip unauthenticated fallback)
    github_private_orgs: str = "slaclab"

    # URL shown in "SLAC Members Only" badge; configurable by admin
    github_access_instructions_url: str = "/guides/slac-github-access"

    # Shared secret for Next.js → backend trust; None disables the proxy auth path entirely
    internal_api_secret: Optional[str] = None

    # Comma-separated allowed CORS origins; defaults to localhost for dev
    allowed_origins_str: str = "http://localhost:3000"

    # JWT Bearer auth (Path 3) — CLI tools with SLAC-issued tokens
    # JWKS URI is fetched automatically; keys are cached in memory and refreshed on rotation.
    # Override JWT_JWKS_URI in dev to point at dex-dev.slac.stanford.edu.
    jwt_jwks_uri: str = "https://dex-dev.slac.stanford.edu/keys"
    jwt_algorithm: str = "RS256"
    jwt_issuer: str = "https://dex-dev.slac.stanford.edu"
    # aud claim value — must match what SLAC Dex issues for this application
    jwt_audience: str = "s3df"

    # s3df-oauth2 DPoP-bound access tokens (todo/060). The branch is on only when the issuer,
    # JWKS URI and resource are all set and all three are https URLs (see dpop_disabled_reason).
    oauth2_issuer: Optional[str] = None
    oauth2_jwks_uri: Optional[str] = None
    # The hub's resource indicator: the tokens' required `aud`, and the base of every proof's `htu`.
    oauth2_resource: Optional[str] = None
    oauth2_client_ids: str = "cogito-host"
    dpop_max_age_seconds: int = 60

    @property
    def allowed_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins_str.split(",") if o.strip()]

    @field_validator("internal_api_secret", mode="before")
    @classmethod
    def _strip_internal_api_secret(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        stripped = str(v).strip()
        if stripped and len(stripped) < 32:
            raise ValueError(
                "INTERNAL_API_SECRET must be at least 32 characters. "
                "Generate with: openssl rand -hex 32"
            )
        return stripped if stripped else None

    @field_validator("jwt_algorithm", mode="before")
    @classmethod
    def _validate_jwt_algorithm(cls, v: object) -> str:
        allowed = {"RS256"}
        val = str(v).strip().upper()
        if val not in allowed:
            raise ValueError(f"jwt_algorithm must be one of {allowed}, got {val!r}")
        return val

    @field_validator("oauth2_issuer", "oauth2_jwks_uri", "oauth2_resource", mode="before")
    @classmethod
    def _blank_is_unset(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        stripped = str(v).strip()
        return stripped or None

    @field_validator("oauth2_resource", mode="after")
    @classmethod
    def _resource_without_trailing_slash(cls, v: Optional[str]) -> Optional[str]:
        return v.rstrip("/") if v else v

    @property
    def oauth2_client_id_set(self) -> set[str]:
        return {c.strip() for c in self.oauth2_client_ids.split(",") if c.strip()}

    @property
    def dpop_disabled_reason(self) -> Optional[str]:
        """None when the DPoP branch is on; otherwise why it is off."""
        values = {
            "OAUTH2_ISSUER": self.oauth2_issuer,
            "OAUTH2_JWKS_URI": self.oauth2_jwks_uri,
            "OAUTH2_RESOURCE": self.oauth2_resource,
        }
        if not any(values.values()):
            return "no OAUTH2_* settings"
        for name, value in values.items():
            if not value:
                return f"{name} is not set"
            if not value.startswith("https://"):
                return f"{name} is not an https URL"
        return None

    @property
    def admin_user_set(self) -> set[str]:
        return {u.strip() for u in self.admin_users.split(",") if u.strip()}


settings = Settings()
