"""JWT mint/verify behavior (PRD §3.2)."""

from datetime import UTC, datetime

import jwt as pyjwt
import pytest

from core.config import Settings
from core.identity import SCOPE_MATRIX, Role
from core.tokens.issuer import TokenInvalidError, mint, verify

# 32+ byte HMAC keys keep PyJWT's InsecureKeyLengthWarning out of test output.
TEST_SECRET = "unit-test-secret-0123456789-abcdef-0123"
ATTACKER_SECRET = "attacker-secret-0123456789-abcdef-0123"


def make_settings(
    secret: str = TEST_SECRET,
    issuer: str = "agentic-suite-dev",
    audience: str = "hcm-mcp",
) -> Settings:
    return Settings(jwt_secret=secret, jwt_issuer=issuer, jwt_audience=audience)


@pytest.mark.parametrize("role", list(Role))
def test_mint_verify_round_trip(role: Role) -> None:
    settings = make_settings()
    token = mint(role, "EMP-1002", settings=settings)
    principal = verify(token, settings=settings)
    assert principal.sub == "EMP-1002"
    assert principal.role is role
    assert principal.scopes == SCOPE_MATRIX[role]
    assert len(principal.token_id) == 32
    assert principal.expires_at.tzinfo is not None
    assert principal.expires_at > datetime.now(UTC)
    assert principal.transport == "streamable_http"


def test_transport_is_carried_through() -> None:
    settings = make_settings()
    token = mint(Role.employee, "EMP-1002", settings=settings)
    assert verify(token, transport="stdio", settings=settings).transport == "stdio"


def test_expired_token() -> None:
    settings = make_settings()
    token = mint(Role.employee, "EMP-1002", ttl_seconds=-120, settings=settings)
    with pytest.raises(TokenInvalidError) as excinfo:
        verify(token, settings=settings)
    assert excinfo.value.reason == "expired"


def test_tampered_signature() -> None:
    token = mint(Role.manager, "EMP-1002", settings=make_settings(secret=ATTACKER_SECRET))
    with pytest.raises(TokenInvalidError) as excinfo:
        verify(token, settings=make_settings())
    assert excinfo.value.reason == "invalid_signature"
    # Error messages must never echo token contents.
    assert token not in str(excinfo.value)


def test_wrong_audience() -> None:
    token = mint(Role.employee, "EMP-1002", settings=make_settings(audience="other-api"))
    with pytest.raises(TokenInvalidError) as excinfo:
        verify(token, settings=make_settings())
    assert excinfo.value.reason == "wrong_audience"


def test_wrong_issuer() -> None:
    token = mint(Role.employee, "EMP-1002", settings=make_settings(issuer="rogue-issuer"))
    with pytest.raises(TokenInvalidError) as excinfo:
        verify(token, settings=make_settings())
    assert excinfo.value.reason == "wrong_issuer"


def test_garbage_token_is_malformed() -> None:
    with pytest.raises(TokenInvalidError) as excinfo:
        verify("definitely-not-a-jwt", settings=make_settings())
    assert excinfo.value.reason == "malformed"


def test_bogus_scopes_clamped_to_role_matrix() -> None:
    settings = make_settings()
    inflated = frozenset({"comp.read.self", "headcount.commit", "totally.made.up"})
    token = mint(Role.employee, "EMP-1002", scopes=inflated, settings=settings)
    principal = verify(token, settings=settings)
    assert principal.scopes == frozenset({"comp.read.self"})


def test_unknown_role_rejected() -> None:
    settings = make_settings()
    now = int(datetime.now(UTC).timestamp())
    claims = {
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "sub": "EMP-1002",
        "role": "superuser",
        "scopes": ["comp.read.self"],
        "jti": "f" * 32,
        "iat": now,
        "exp": now + 600,
    }
    token = pyjwt.encode(claims, settings.jwt_secret, algorithm="HS256")
    with pytest.raises(TokenInvalidError) as excinfo:
        verify(token, settings=settings)
    assert excinfo.value.reason == "unknown_role"
