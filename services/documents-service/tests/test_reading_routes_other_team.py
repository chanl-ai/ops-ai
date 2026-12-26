"""A team's file on the reading, page image and layout routes, asked for by someone outside the team, by failure mode:
a person in another team of the same tenant reading its stored reading, a page's picture or its layout by the file's
id; a second team that holds the same bytes being served the first team's reading, or losing its own when the first
team's file is deleted; and a person of another tenant reading any of them.

Team one's reading and layout are both stored before anyone else asks, so each has something to answer, and every
refusal is checked beside team one's own answer on the same route. files-service is faked at its routes, where a file
belongs to the tenant and team its token names; the readings are rows in the test database."""

from __future__ import annotations

import io
from typing import Annotated

import httpx
import pytest
import sqlalchemy as sa
from fastapi import Header, Request
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store.metadata import ROLE
from ops_documents.store.readings import documents_readings
from ops_identity import Principal, current_caller, current_principal
from ops_store import isolation

from .conftest import OPS, Make, Service
from .test_readings import token
from .test_vision_reader import PDF

ONE = "team_ops"
TWO = "team_claims"
AS_TWO = {"X-Team-Id": TWO}
# What the file says; a refusal carries none of it.
HELD = ["Okafor", "PAT-5521", "follow-up visit"]
LETTER_LINES = [
    "Harbor Pine Family Clinic",
    "Patient Maria Okafor",
    "Account id PAT-5521",
    "Your follow-up visit is booked.",
]
# The five routes that serve a file's reading, a page's picture or its layout: a name, the verb and the path.
ROUTES = [
    ("POST /v1/documents/readings", "POST", "/v1/documents/readings"),
    ("GET /v1/documents/readings/{fileId}", "GET", "/v1/documents/readings/{fileId}"),
    ("GET /v1/documents/readings/{fileId}/pages/1/image", "GET", "/v1/documents/readings/{fileId}/pages/1/image"),
    ("POST /v1/documents/layout", "POST", "/v1/documents/layout"),
    ("GET /v1/documents/layout/{fileId}", "GET", "/v1/documents/layout/{fileId}"),
]


def letter() -> bytes:
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=LETTER, invariant=1)
    for i, line in enumerate(LETTER_LINES):
        c.drawString(72, 720 - 24 * i, line)
    c.showPage()
    c.save()
    return buf.getvalue()


async def ask(c: httpx.AsyncClient, verb: str, path: str, fid: str, headers: dict[str, str]) -> httpx.Response:
    if verb == "POST":
        return await c.post(path, json={"fileId": fid}, headers=headers)
    return await c.get(path.format(fileId=fid), headers=headers)


def holds(r: httpx.Response) -> list[str]:
    """What of the file an answer carries: its words, or a page's picture."""
    found = [h for h in HELD if h.encode() in r.content]
    return [*found, "a page image"] if r.headers.get("content-type", "").startswith("image/") else found


async def read_by_team_one(s: Service, c: httpx.AsyncClient) -> str:
    """Team one's letter with its reading and its layout stored, each route answering team one with the file."""
    fid = await s.stored(letter(), name="clinic-letter.pdf", team=ONE, mime=PDF)
    for name, verb, path in ROUTES:
        mine = await ask(c, verb, path, fid, OPS)
        assert mine.status_code == 200 and holds(mine), f"{name} answers the file's own team with it: {mine.text[:300]}"
    return fid


def as_person_of(s: Service, tenant: str) -> None:
    """Every later call is a person of `tenant`, a builder in a team of the same id as team one."""

    async def person(request: Request, x_team_id: Annotated[str | None, Header()] = None) -> Principal:
        p = Principal(
            kind="person", sub="usr_else", email="r.adeyemi@otherbank.example", name="r.adeyemi", tenant_id=tenant,
            team_id=ONE, team_ids=[ONE], roles={ONE: "builder"}, scopes=[], auth_method="session",
            security_team="team_security",
        )  # fmt: skip
        isolation.enter_caller(p, dev=False)
        return p

    s.app.dependency_overrides[current_caller] = person
    s.app.dependency_overrides[current_principal] = person


async def readings_seen_by(engine: AsyncEngine, tenant: str, team: str, digest: str) -> list[tuple[str, str]]:
    """The team and status of each stored reading of the bytes that `team` can see, under the database's own rules."""
    r = documents_readings.c
    with isolation.scope(tenant, team):
        async with isolation.isolated_tx(engine, role=ROLE) as conn:
            rows = await conn.execute(sa.select(r.team, r.status).where(r.file_digest == digest))
            return sorted((str(t), str(status)) for t, status in rows)


@pytest.mark.parametrize(("name", "verb", "path"), ROUTES, ids=[name for name, _, _ in ROUTES])
async def test_a_person_in_another_team_gets_not_found_for_a_teams_file_on_every_reading_route(
    make: Make, name: str, verb: str, path: str
) -> None:
    s = make()
    async with s.client as c:
        fid = await read_by_team_one(s, c)
        theirs = await ask(c, verb, path, fid, AS_TWO)
    assert theirs.status_code == 404, (
        f"{name} answers a person in another team {theirs.status_code}: {theirs.text[:300]}"
    )
    assert not holds(theirs), f"{name} shows a person in another team {holds(theirs)} of the file"


async def test_a_second_team_with_the_same_bytes_reads_its_own_reading_and_keeps_it_when_the_first_teams_file_goes(
    make: Make, engine: AsyncEngine
) -> None:
    s = make()
    async with s.client as c:
        mine = await read_by_team_one(s, c)
        theirs = await s.stored(letter(), name="clinic-letter.pdf", team=TWO, mime=PDF)
        before = {name: await ask(c, verb, path, theirs, AS_TWO) for name, verb, path in ROUTES}
        unread = {name: r.text[:200] for name, r in before.items() if r.status_code != 200 or not holds(r)}
        assert not unread, f"the second team reads its own file of the bytes: {unread}"
        digest = before["POST /v1/documents/readings"].json()["data"]["digest"]
        both = [await readings_seen_by(engine, s.tenant, team, digest) for team in (ONE, TWO)]
        # The file is deleted in files-service, and the workflow on that trigger purges what the team read from it.
        s.files.files.pop(mine)
        purged = await c.post("/v1/documents/purge", json={"fileId": mine}, headers=token(s.tenant, "documents:delete"))
        after = {name: await ask(c, verb, path, theirs, AS_TWO) for name, verb, path in ROUTES}
        left = [await readings_seen_by(engine, s.tenant, team, digest) for team in (ONE, TWO)]
    assert theirs != mine, "each team holds its own file of the bytes"
    assert [sorted({team for team, _ in rows}) for rows in both] == [[ONE], [TWO]], (
        f"each team has its own stored readings of the bytes and sees no other's: {both}"
    )
    assert all(status == "done" for rows in both for _, status in rows), both
    assert purged.status_code == 200 and purged.json()["data"]["readings"] == len(both[0]), purged.text
    lost = {name: r.text[:200] for name, r in after.items() if r.status_code != 200 or not holds(r)}
    assert not lost, f"the second team's own file no longer reads after the first team's was deleted: {lost}"
    assert left == [[], both[1]], f"only the first team's readings went with its file: {left}"


async def test_a_person_of_another_tenant_gets_not_found_for_the_file_on_every_reading_route(
    make: Make, tenant: str
) -> None:
    s = make()
    async with s.client as c:
        fid = await read_by_team_one(s, c)
        as_person_of(s, f"{tenant}_other")
        answers = {name: await ask(c, verb, path, fid, OPS) for name, verb, path in ROUTES}
    found = {name: r.status_code for name, r in answers.items() if r.status_code != 404}
    assert not found, f"a person of another tenant is answered for the file: {found}"
    shown = {name: holds(r) for name, r in answers.items() if holds(r)}
    assert not shown, f"a person of another tenant reads {shown} of the file"
