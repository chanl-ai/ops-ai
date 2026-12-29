"""A wrong app secret ends no person's sign-in at the regular renewal or in a call."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.auth import AuthFailed

from .test_personal_sign_in import JAMES, TEAM, bearer, connection
from .test_personal_sign_in import rig as calls
from .test_sign_in_keepalive import IDLE, System, _held, _teams, rig  # pyright: ignore[reportPrivateUsage]

pytestmark = pytest.mark.usefixtures("signs_out_after")


class WrongSecret(System):
    """A sign-in system that refuses the app itself, as it does once the app secret was changed."""

    def handle(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client"})


async def test_a_wrong_app_secret_at_the_regular_renewal_ends_no_persons_sign_in(
    engine: AsyncEngine, tenant: str
) -> None:
    store, tokens, keepalive = rig(engine, WrongSecret())
    await _teams(engine, tenant, TEAM)
    conn = await connection(store, tenant, "person")
    await _held(engine, tokens, tenant, conn, "rt-james", idle=IDLE, person=JAMES.sub)
    assert await keepalive.once() == 0
    held = await store.token(tenant, conn, JAMES.sub)
    assert held is not None and held.refused_at is None, held


async def test_a_wrong_app_secret_in_a_call_ends_no_persons_sign_in(engine: AsyncEngine, tenant: str) -> None:
    store, tokens, auth = calls(engine, httpx.AsyncClient(transport=httpx.MockTransport(WrongSecret().handle)))
    conn = await connection(store, tenant, "person")
    await tokens.store_answer(tenant, conn, {"access_token": "at", "refresh_token": "rt", "expires_in": 1}, JAMES.sub)
    with pytest.raises(AuthFailed) as failed:
        await bearer(auth, tenant, conn, JAMES)
    held = await store.token(tenant, conn, JAMES.sub)
    assert (failed.value.code, held is not None and held.refused_at) == ("AUTH_FAILED", None), str(failed.value)
