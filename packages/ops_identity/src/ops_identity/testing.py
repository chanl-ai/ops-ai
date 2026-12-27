"""For tests that mint platform tokens themselves.

A test module often mints its people's tokens once, at import, and the suite then runs for longer than a short
lifetime: every request after the deadline is a 401 that says nothing about the code under test. Person and service
tokens minted for tests live this long instead. A test about expiry passes its own short `ttl_s` and `now`.
"""

from __future__ import annotations

from ops_policy import Ed25519Signer

from .resolve import mint_service_token

# GitHub ends every job after 6 hours, so no suite run can outlive a token minted at import.
TEST_TOKEN_TTL_S = 6 * 3600


def service_token(
    signer: Ed25519Signer,
    *,
    service: str,
    audience: str,
    tenant_id: str | None,
    ttl_s: int = TEST_TOKEN_TTL_S,
    scopes: list[str] | None = None,
    team_id: str | None = None,
) -> str:
    """The token one service presents to another (`mint_service_token`), with a test's lifetime: the product's 60
    seconds run out on a loaded machine while a test still sends the token. The one mint a test calls for a service
    token (scripts/tests/test_test_token_lifetime.py)."""
    return mint_service_token(
        signer, service=service, audience=audience, tenant_id=tenant_id, ttl_s=ttl_s, scopes=scopes, team_id=team_id
    )
