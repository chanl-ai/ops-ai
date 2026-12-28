"""Only a refusal ends a sign-in, by answer: a page or an empty body with 200, a blocked or missing page, and a 400 or
401 page keep it. An OAuth error sent with 200 ends it."""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_tools.auth import AuthFailed
from ops_tools.store.connections import SHARED

from .test_personal_sign_in import JAMES, bearer, connection, rig

SPENT = {"access_token": "at-old", "refresh_token": "rt-old", "expires_in": 1}
NOT_REFUSALS = {
    "a page with 200": lambda: httpx.Response(200, text="<html>maintenance</html>"),
    "an empty answer": lambda: httpx.Response(200, json={}),
    "a blocked page": lambda: httpx.Response(403, text="<html>blocked</html>"),
    "a missing page": lambda: httpx.Response(404, text="<html>not found</html>"),
    "a page with 400": lambda: httpx.Response(400, text="<html>bad request</html>"),
    "a page with 401": lambda: httpx.Response(401, text="<html>sign in to the proxy</html>"),
}


@pytest.mark.parametrize("whose", ["person", "team"])
@pytest.mark.parametrize("first", list(NOT_REFUSALS))
async def test_an_answer_that_refuses_nothing_ends_no_sign_in(
    engine: AsyncEngine, tenant: str, whose: str, first: str
) -> None:
    answers = [
        NOT_REFUSALS[first](),
        httpx.Response(200, json={"access_token": "at-new", "expires_in": 3600}),
    ]
    store, tokens, auth = rig(engine, httpx.AsyncClient(transport=httpx.MockTransport(lambda _: answers.pop(0))))
    conn = await connection(store, tenant, whose)
    holder = JAMES.sub if whose == "person" else SHARED
    await tokens.store_answer(tenant, conn, SPENT, holder)
    with pytest.raises(AuthFailed) as failed:
        await bearer(auth, tenant, conn, JAMES)
    held, found = await store.token(tenant, conn, holder), await store.get(tenant, conn)
    assert held is not None and found is not None
    marked = (failed.value.code, held.refused_at is not None, found.status)
    assert marked == ("AUTH_FAILED", False, "healthy"), str(failed.value)
    assert await bearer(auth, tenant, conn, JAMES) == "Bearer at-new"


async def test_a_refusal_sent_with_200_still_ends_the_sign_in(engine: AsyncEngine, tenant: str) -> None:
    refused = httpx.MockTransport(lambda _: httpx.Response(200, json={"error": "bad_refresh_token"}))
    store, tokens, auth = rig(engine, httpx.AsyncClient(transport=refused))
    conn = await connection(store, tenant, "person")
    await tokens.store_answer(tenant, conn, SPENT, JAMES.sub)
    with pytest.raises(AuthFailed):
        await bearer(auth, tenant, conn, JAMES)
    held = await store.token(tenant, conn, JAMES.sub)
    assert held is not None and held.refused_at is not None
