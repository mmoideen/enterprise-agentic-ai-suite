"""Dev JWT issuing and verification (HS256; PRD §3.2).

Demo-grade by design: one shared secret from settings, no rotation, no
revocation. Verification failures surface as ``TokenInvalidError`` with a
machine-readable ``reason`` and never echo token contents.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

import jwt

from core.config import Settings, get_settings
from core.identity import SCOPE_MATRIX, Principal, Role

_ALGORITHM = "HS256"
_LEEWAY_SECONDS = 30


class TokenInvalidError(Exception):
    """A bearer token failed verification.

    ``reason`` is one of: ``expired``, ``invalid_signature``,
    ``wrong_audience``, ``wrong_issuer``, ``malformed``, ``unknown_role``.
    The message never includes token contents.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(f"token verification failed: {reason}")
        self.reason = reason


def mint(
    role: Role,
    sub: str,
    ttl_seconds: int = 3600,
    scopes: frozenset[str] | None = None,
    *,
    settings: Settings | None = None,
) -> str:
    """Mint a signed dev JWT for *role*/*sub*.

    ``scopes`` defaults to the role's scope-matrix row. Callers may pass a
    different set (e.g. to demo clamping); verification intersects claimed
    scopes with the matrix regardless.
    """
    cfg = settings if settings is not None else get_settings()
    now = datetime.now(UTC)
    claim_scopes = SCOPE_MATRIX[role] if scopes is None else scopes
    claims = {
        "iss": cfg.jwt_issuer,
        "aud": cfg.jwt_audience,
        "sub": sub,
        "role": role.value,
        "scopes": sorted(claim_scopes),
        "jti": uuid.uuid4().hex,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
    }
    return jwt.encode(claims, cfg.jwt_secret, algorithm=_ALGORITHM)


def verify(
    token: str,
    *,
    transport: Literal["streamable_http", "stdio"] = "streamable_http",
    settings: Settings | None = None,
) -> Principal:
    """Verify *token* and return the authenticated ``Principal``.

    Signature, audience, issuer, and lifetime (30s leeway) are enforced.
    Claimed scopes are intersected with the role's scope-matrix row, so a
    token can never grant more than its role allows.
    """
    cfg = settings if settings is not None else get_settings()
    try:
        claims = jwt.decode(
            token,
            cfg.jwt_secret,
            algorithms=[_ALGORITHM],
            audience=cfg.jwt_audience,
            issuer=cfg.jwt_issuer,
            leeway=_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "sub", "jti"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenInvalidError("expired") from exc
    except jwt.InvalidAudienceError as exc:
        raise TokenInvalidError("wrong_audience") from exc
    except jwt.InvalidIssuerError as exc:
        raise TokenInvalidError("wrong_issuer") from exc
    except jwt.InvalidSignatureError as exc:
        raise TokenInvalidError("invalid_signature") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenInvalidError("malformed") from exc

    try:
        role = Role(claims.get("role"))
    except ValueError as exc:
        raise TokenInvalidError("unknown_role") from exc

    raw_scopes = claims.get("scopes", [])
    if not isinstance(raw_scopes, list):
        raise TokenInvalidError("malformed")
    claimed = frozenset(scope for scope in raw_scopes if isinstance(scope, str))

    return Principal(
        sub=str(claims["sub"]),
        role=role,
        scopes=claimed & SCOPE_MATRIX[role],
        token_id=str(claims["jti"]),
        expires_at=datetime.fromtimestamp(claims["exp"], tz=UTC),
        transport=transport,
    )
