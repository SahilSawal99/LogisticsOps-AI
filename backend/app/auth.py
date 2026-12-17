"""
Who is calling, and what they are allowed to do.

Before this module the API had no authentication of any kind: anyone who could
reach the port could read every complainant's name, email and complaint text,
and could approve a reply committing a refund. CORS does not help with that --
it is a browser convention, and `curl` has never heard of it.

Two decisions shape this file.

**Keys identify a person, not the service.** A single shared secret would
authenticate the caller and still leave `decided_by` as free text, so the
question "who approved this refund?" would stay unanswerable. Each key belongs
to one named operator, and `audit.py` records that name rather than anything
the client sent.

**Only hashes live in configuration.** `API_KEYS` holds SHA-256 digests. A
leaked `.env`, log line or process dump exposes no usable credential. SHA-256
without a slow KDF is the right call *here* specifically because these are
256-bit random keys, not passwords: there is no dictionary to attack, so
bcrypt's work factor would buy nothing and cost a hash on every request.

Keys are minted with `python -m scripts.mint_api_key`, which prints the secret
once and the line to paste into `.env`.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from enum import IntEnum
from typing import Annotated

from fastapi import Depends, Header, HTTPException, status

from .config import Settings, get_settings

logger = logging.getLogger(__name__)


class Role(IntEnum):
    """
    Ordered, so a check is `principal.role >= Role.APPROVER` rather than a set
    membership test that has to be kept in step with every new role.
    """

    VIEWER = 10      # read the queue and the reports
    APPROVER = 20    # decide approvals, send replies, spend money on the model
    ADMIN = 30       # upload and delete reference documents

    @classmethod
    def parse(cls, raw: str) -> "Role":
        try:
            return cls[raw.strip().upper()]
        except KeyError:
            raise ValueError(
                f"Unknown role {raw!r}; expected one of: "
                + ", ".join(r.name.lower() for r in cls)
            ) from None


@dataclass(frozen=True)
class Principal:
    """One authenticated operator."""

    name: str
    role: Role

    @property
    def is_anonymous(self) -> bool:
        return self.name == ANONYMOUS.name


# Used only when the API is deliberately running open in development. It is a
# real Principal rather than None so that every call site downstream -- the
# audit log in particular -- has a name to record, and an audit entry reading
# "development (unauthenticated)" is honest in a way that a blank field is not.
ANONYMOUS = Principal(name="development (unauthenticated)", role=Role.ADMIN)


def hash_key(secret: str) -> str:
    """The digest stored in configuration for a given secret."""
    return hashlib.sha256(secret.strip().encode()).hexdigest()


def parse_api_keys(raw: str) -> dict[str, Principal]:
    """
    Parse `API_KEYS` into {digest: principal}.

    Format, comma-separated:  <sha256>:<operator name>:<role>
    Example: 9f86d0...:dana.reed:approver

    A malformed entry raises rather than being skipped. Silently dropping one
    would mean a key that quietly stops working, or worse, a role that quietly
    reads as something else.
    """
    principals: dict[str, Principal] = {}

    # Forgive one paste mistake, and only one: the whole `.env` line pasted
    # into a hosting dashboard's value box, so the value itself begins
    # `API_KEYS=`, sometimes wrapped in the quotes a .env file allows. Render
    # asks for the name and the value in separate fields, and copying the
    # line from `.env` -- which the deployment guide pointed at -- produces
    # exactly this, and a service that will not start. Stripping it changes
    # nothing about what counts as a valid key: every entry below is still
    # checked as strictly as before.
    raw = raw.strip()
    if raw.upper().startswith("API_KEYS="):
        raw = raw[len("API_KEYS="):].strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1].strip()

    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        if len(parts) != 3:
            raise ValueError(
                f"Malformed API_KEYS entry {entry!r}: expected "
                "<sha256>:<name>:<role>"
            )
        digest, name, role = (p.strip() for p in parts)
        if len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest.lower()):
            raise ValueError(
                f"Malformed API_KEYS entry for {name!r}: the first field must be "
                "a SHA-256 hex digest, not the key itself. Mint one with "
                "`python -m scripts.mint_api_key`."
            )
        if not name:
            raise ValueError(f"Malformed API_KEYS entry {entry!r}: the name is empty")
        principals[digest.lower()] = Principal(name=name, role=Role.parse(role))
    return principals


def _lookup(secret: str, principals: dict[str, Principal]) -> Principal | None:
    """
    Find the principal for a presented key, in constant time.

    Every configured digest is compared even after a match, so the time taken
    does not reveal how many keys are configured or where in the list a given
    key sits.
    """
    presented = hash_key(secret)
    found: Principal | None = None
    for digest, principal in principals.items():
        if hmac.compare_digest(presented, digest):
            found = principal
    return found


def _credential(authorization: str | None, x_api_key: str | None) -> str | None:
    """Accept either `Authorization: Bearer <key>` or `X-API-Key: <key>`."""
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    return None


async def current_principal(
    authorization: Annotated[str | None, Header()] = None,
    x_api_key: Annotated[str | None, Header()] = None,
    settings: Settings = Depends(get_settings),
) -> Principal:
    """
    Resolve the caller, or refuse.

    With no keys configured the behaviour depends on DEBUG, matching how this
    codebase already treats a wildcard CORS origin: open in development, and a
    refusal to start in anything else. `lifespan` enforces the refusal, so by
    the time a request arrives an unconfigured service is known to be a
    development one.
    """
    principals = settings.api_key_principals

    if not principals:
        # Open access is a development convenience, and only that. Startup
        # already refuses an unauthenticated production config, but this is
        # the line that actually hands out admin, so it checks for itself:
        # a configuration that slips past startup -- as an empty-parsing
        # API_KEYS did -- must fail closed here, not open.
        if settings.debug and not settings.is_production:
            return ANONYMOUS
        raise HTTPException(
            status_code=503,
            detail="Authentication is not configured on this server.",
        )

    secret = _credential(authorization, x_api_key)
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This endpoint needs an API key, as `X-API-Key` or "
                   "`Authorization: Bearer <key>`.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    principal = _lookup(secret, principals)
    if principal is None:
        # Deliberately not logging the key, nor any prefix of it.
        logger.warning("Rejected an API call presenting an unrecognised key")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That API key is not recognised.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return principal


def require(minimum: Role):
    """
    Dependency factory: `Depends(require(Role.APPROVER))`.

    Returns the principal, so an endpoint that needs to record who acted takes
    one dependency rather than two.
    """

    async def _dependency(
        principal: Principal = Depends(current_principal),
    ) -> Principal:
        if principal.role < minimum:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This action needs the {minimum.name.lower()} role; "
                       f"{principal.name} has {principal.role.name.lower()}.",
            )
        return principal

    return _dependency


# Convenience aliases, so the endpoints read as the permission they need.
RequireViewer = Annotated[Principal, Depends(require(Role.VIEWER))]
RequireApprover = Annotated[Principal, Depends(require(Role.APPROVER))]
RequireAdmin = Annotated[Principal, Depends(require(Role.ADMIN))]
