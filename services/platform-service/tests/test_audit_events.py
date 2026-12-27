"""Audit entries other services record (ops_store.audit), by failure mode: an entry that never reaches the Audit page,
one delivered twice and shown twice, one naming its person by email and shown without their name, a token without the
scope or without a team writing to the log."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from ops_identity.testing import TEST_TOKEN_TTL_S, service_token

from .conftest import CALLER, Platform
from .test_audit_route import audit
from .test_members import as_admin


def _token(tenant: str, team: str | None, scopes: list[str]) -> dict[str, str]:
    token = service_token(
        CALLER,
        service="agents",
        audience="platform",
        tenant_id=tenant,
        team_id=team,
        scopes=scopes,
        ttl_s=TEST_TOKEN_TTL_S,
    )
    return {"Authorization": f"Bearer {token}"}


def _event(key: str) -> dict[str, Any]:
    return {
        "name": "audit.recorded",
        "key": key,
        "actor": "usr_builder",
        "payload": {
            "action": "knowledge.source.settings",
            "targetKind": "knowledge_source",
            "targetId": "src_help",
            "requestId": key,
            "detail": {"summary": "Changed the settings of source Help centre: schedule", "changed": ["schedule"]},
        },
    }


async def test_a_delivered_entry_shows_on_the_audit_page_once_however_often_it_arrives(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    team = h["X-Team-Id"]
    key = f"aud_{uuid4().hex}"
    service = _token(admin.tenant_id, team, ["audit:create"])
    first = await platform.internal.post("/v1/audit-events", json=_event(key), headers=service)
    again = await platform.internal.post("/v1/audit-events", json=_event(key), headers=service)
    assert (first.json()["data"]["written"], again.json()["data"]["written"]) == (True, False), (first.text, again.text)
    rows = [e for e in (await audit(platform, h))["data"] if e["id"] == key]
    assert len(rows) == 1, rows
    assert rows[0]["summary"] == "Changed the settings of source Help centre: schedule"
    assert (rows[0]["targetKind"], rows[0]["kind"]) == ("knowledge_source", "edited")


async def test_an_entry_that_names_its_person_by_email_shows_their_name(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    me = (await platform.public.get("/v1/me", headers=h)).json()["data"]["user"]
    key = f"aud_{uuid4().hex}"
    sent = {**_event(key), "actor": me["email"]}
    service = _token(admin.tenant_id, h["X-Team-Id"], ["audit:create"])
    r = await platform.internal.post("/v1/audit-events", json=sent, headers=service)
    assert r.json()["data"]["written"] is True, r.text
    rows = [e for e in (await audit(platform, h))["data"] if e["id"] == key]
    assert [(e["actorName"], e["actorEmail"]) for e in rows] == [(me["name"], me["email"])], rows


async def test_a_publish_named_by_email_shows_the_person_and_the_record_in_publishes(platform: Platform) -> None:
    """A service names a person by email; the page shows who they are, and lists the entry under Publishes."""
    admin, h = await as_admin(platform)
    key = f"aud_{uuid4().hex}"
    published = {
        "action": "publish.published",
        "targetKind": "agent",
        "targetId": "ag_1",
        "requestId": key,
        "detail": {"summary": "Published agent Payee checker v1", "name": "Payee checker"},
    }
    sent = await platform.internal.post(
        "/v1/audit-events",
        json={**_event(key), "actor": admin.email.upper(), "payload": published},
        headers=_token(admin.tenant_id, h["X-Team-Id"], ["audit:create"]),
    )
    assert sent.status_code == 200, sent.text
    rows = [e for e in (await audit(platform, h, view="publishes"))["data"] if e["id"] == key]
    assert [(r["actorEmail"], r["kind"], r["targetName"]) for r in rows] == [
        (admin.email, "published", "Payee checker")
    ]


async def test_a_row_gives_the_reason_its_entry_holds_and_null_without_one(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    reasons = {"publish.returned": "The daily limit is missing", "publish.withdrawn": None}
    for action, reason in reasons.items():
        event = _event(f"aud_{uuid4().hex}")
        event["payload"] |= {"action": action, "detail": {"summary": "x"} | ({"reason": reason} if reason else {})}
        service = _token(admin.tenant_id, h["X-Team-Id"], ["audit:create"])
        sent = await platform.internal.post("/v1/audit-events", json=event, headers=service)
        assert sent.status_code == 200, sent.text
    rows = (await audit(platform, h, view="publishes"))["data"]
    assert {r["action"]: r["reason"] for r in rows} == reasons, rows


async def test_a_token_without_the_scope_or_a_team_writes_nothing(platform: Platform) -> None:
    admin, h = await as_admin(platform)
    team = h["X-Team-Id"]
    no_scope = await platform.internal.post(
        "/v1/audit-events", json=_event(f"aud_{uuid4().hex}"), headers=_token(admin.tenant_id, team, [])
    )
    assert no_scope.status_code == 403 and no_scope.json()["error"]["code"] == "scope_required"
    no_team = await platform.internal.post(
        "/v1/audit-events", json=_event(f"aud_{uuid4().hex}"), headers=_token(admin.tenant_id, None, ["audit:create"])
    )
    assert no_team.status_code == 403 and no_team.json()["error"]["code"] == "team_required"
