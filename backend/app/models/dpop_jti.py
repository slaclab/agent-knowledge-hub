from __future__ import annotations

from datetime import datetime

from beanie import Document
from pymongo import ASCENDING, IndexModel


class DpopProofJti(Document):
    """A DPoP proof `jti` already used, kept until its `iat` window has passed (todo/060 FR-4).

    The unique index is the replay check, shared by every backend replica. The TTL index lets
    MongoDB delete each entry at `expires_at`.
    """

    jti: str
    expires_at: datetime

    class Settings:
        name = "dpop_proof_jtis"
        indexes = [
            IndexModel([("jti", ASCENDING)], unique=True, name="jti_unique"),
            IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0, name="expires_at_ttl"),
        ]
