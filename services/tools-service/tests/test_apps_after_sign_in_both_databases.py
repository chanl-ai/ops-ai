"""The apps list as a person reads it after signing in to an app's account, on both databases, by failure mode: a
sign-in with no test result yet reads as connected, also one stored with the JSON word null; a new sign-in stores an
empty test result and drops the last one's failed test or refusal; and a card with no account keeps its own state."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_service_kit.listing import ListParams
from ops_store import isolation
from ops_tools.store.app_cards import AppCards, CardRow
from ops_tools.store.connections import ConnectionStore, NewAccount, TokenWrite, connection_tokens
from ops_tools.store.tenancy import ROLE

TEAM, PERSON, OTHER = "team_cards", "usr_priya", "usr_sam"
ACCOUNT = "ca_desk"
DESK, WIKI = "plugin:test.desk", "plugin:test.wiki"


@pytest.fixture
def engine(both_engine: AsyncEngine) -> AsyncEngine:
    """This file runs on PostgreSQL and SQL Server (conftest.database_url)."""
    return both_engine


def _card(app: str, name: str, *, state: str, account: str | None) -> CardRow:
    sign_in = "person" if account else None
    return CardRow(
        id=app, kind="plugin", name=name, category=None, state=state, sign_in=sign_in, own_account=account,
        connection_id=account, due_at=None,
    )  # fmt: skip


async def _cards(engine: AsyncEngine, tenant: str) -> ConnectionStore:
    """Two cards: Desk, whose state is each person's own sign-in on ACCOUNT, and Wiki, which has no account."""
    now = datetime.now(UTC)
    row: NewAccount = {
        "tenant_id": tenant,
        "id": ACCOUNT,
        "app_id": DESK,
        "team_id": TEAM,
        "name": "Desk",
        "auth_kind": "oauth2_auth_code",
        "sign_in": "person",
        "team_backup": False,
        "status": "healthy",
        "revision": 1,
        "created_by": "t",
        "created_at": now,
        "updated_by": "t",
        "updated_at": now,
    }
    store = ConnectionStore(engine)
    desk = _card(DESK, "Desk", state="needs_sign_in", account=ACCOUNT)
    wiki = _card(WIKI, "Wiki", state="not_connected", account=None)
    with isolation.scope(tenant, TEAM):
        assert await store.create(row, actor="t", at=now)
        await AppCards(engine).rebuild(tenant, TEAM, [desk, wiki], stamp="s1")
    return store


async def _sign_in(store: ConnectionStore, tenant: str) -> None:
    token = TokenWrite(access_ct="ct", scopes=[], rotations=0, refreshed_at=datetime.now(UTC))
    with isolation.scope(tenant, TEAM):
        await store.replace_token(tenant, ACCOUNT, token, PERSON)


async def _states(engine: AsyncEngine, tenant: str, person: str) -> dict[str, str]:
    """Each card's state as the list decides it for `person`: the one appState filter that finds the card."""
    found: dict[str, str] = {}
    with isolation.scope(tenant, TEAM):
        for state in ("connected", "test_failed", "needs_sign_in", "not_connected"):
            params = ListParams(page_size=50, filters={"appState": [state]})
            page, _ = await AppCards(engine).page(tenant, TEAM, params, builtins=False, person=person, is_person=True)
            for card in page["data"]:
                assert card["id"] not in found, (card, found)
                found[card["id"]] = state
    return found


async def test_a_team_with_no_app_reads_an_empty_list(engine: AsyncEngine, tenant: str) -> None:
    with isolation.scope(tenant, TEAM):
        page, counts = await AppCards(engine).page(
            tenant, TEAM, ListParams(page_size=50), builtins=False, person=PERSON, is_person=True
        )
    assert (page["data"], counts) == ([], {"all": 0, "connected": 0, "available": 0})


async def test_an_app_reads_connected_after_a_sign_in_with_no_test_result_yet(engine: AsyncEngine, tenant: str) -> None:
    store = await _cards(engine, tenant)
    assert await _states(engine, tenant, PERSON) == {DESK: "needs_sign_in", WIKI: "not_connected"}
    await _sign_in(store, tenant)
    assert await _states(engine, tenant, PERSON) == {DESK: "connected", WIKI: "not_connected"}
    assert await _states(engine, tenant, OTHER) == {DESK: "needs_sign_in", WIKI: "not_connected"}


async def test_the_whole_list_counts_an_app_signed_in_to_and_not_yet_tested(engine: AsyncEngine, tenant: str) -> None:
    store = await _cards(engine, tenant)
    await _sign_in(store, tenant)
    with isolation.scope(tenant, TEAM):
        page, counts = await AppCards(engine).page(
            tenant, TEAM, ListParams(page_size=50), builtins=False, person=PERSON, is_person=True
        )
    assert [c["id"] for c in page["data"]] == [DESK, WIKI], page["data"]
    assert counts == {"all": 2, "connected": 1, "available": 1}, counts


async def test_signing_in_again_drops_the_failed_test_of_the_sign_in_before(engine: AsyncEngine, tenant: str) -> None:
    store = await _cards(engine, tenant)
    await _sign_in(store, tenant)
    with isolation.scope(tenant, TEAM):
        assert await store.set_token_test(tenant, ACCOUNT, PERSON, {"status": "failed", "message": "refused"})
    assert (await _states(engine, tenant, PERSON))[DESK] == "test_failed"
    await _sign_in(store, tenant)
    assert (await _states(engine, tenant, PERSON))[DESK] == "connected"


async def test_signing_in_again_after_a_refusal_reads_connected(engine: AsyncEngine, tenant: str) -> None:
    store = await _cards(engine, tenant)
    await _sign_in(store, tenant)
    with isolation.scope(tenant, TEAM):
        assert await store.mark_refused(tenant, ACCOUNT, PERSON, reason="expired", at=datetime.now(UTC))
    assert (await _states(engine, tenant, PERSON))[DESK] == "needs_sign_in"
    await _sign_in(store, tenant)
    assert (await _states(engine, tenant, PERSON))[DESK] == "connected"


async def _stored(engine: AsyncEngine, tenant: str) -> str | None:
    """The person's test result as text, as the row holds it."""
    t = connection_tokens.c
    q = sa.select(sa.cast(t.test, sa.Unicode())).where(t.tenant_id == tenant, t.person_id == PERSON)
    with isolation.scope(tenant, TEAM):
        async with isolation.isolated_tx(engine, role=ROLE) as c:
            return (await c.execute(q)).scalar_one()


async def test_a_test_result_stored_as_the_word_null_reads_as_none_yet(engine: AsyncEngine, tenant: str) -> None:
    store = await _cards(engine, tenant)
    await _sign_in(store, tenant)
    t = connection_tokens
    older = t.update().where(t.c.tenant_id == tenant, t.c.person_id == PERSON).values(test=sa.JSON.NULL)
    with isolation.scope(tenant, TEAM):
        async with isolation.isolated_tx(engine, role=ROLE) as c:
            assert (await c.execute(older)).rowcount == 1
    assert await _stored(engine, tenant) == "null"
    assert await _states(engine, tenant, PERSON) == {DESK: "connected", WIKI: "not_connected"}
    assert await _stored(engine, tenant) == "null", "the list changes no row"


async def test_a_sign_in_stores_an_empty_test_result(engine: AsyncEngine, tenant: str) -> None:
    store = await _cards(engine, tenant)
    for _ in range(2):
        await _sign_in(store, tenant)
        assert await _stored(engine, tenant) is None
