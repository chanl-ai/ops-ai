# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""Starting a document from the team's template by chat. By failure mode, security first: a service with nobody behind
it, or acting for someone who may make no document, reads the templates or writes one, and a team sees another's (T1);
the document made is not the template's, or the assistant is not told what is left to fill (T2); a search in the
person's own words finds nothing and the assistant takes it that the team has no templates (T3); a second try at the
message makes a second document (T4); a template that is gone still makes something (T5); the assistant sends its
own parts beside the template, is refused, and tries again without the template (T6). Saving a document as a template:
a person who may not publish adds one for the whole team, through the assistant or by a service's own call (T7);
one is added before the person said yes, or a taken name or a value still typed is not told (T8).

Both services run as processes (document_stack.py)."""

from __future__ import annotations

import json
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pytest

from ops_identity.testing import service_token

from .document_stack import OTHER_TEAM, SIGNERS, TEAM, WRITTEN, Stack, document_stack, email, person_token

SHIPPED = Path(__file__).parents[3] / "scripts/sample-team/templates"
TEMPLATES = f"{WRITTEN}/templates"
LOAN = "tpl_loan-proposal"
ASK = {"template": LOAN, "title": "Loan proposal for Alder Street Bakery"}


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> Generator[Stack]:
    with document_stack(tmp_path_factory.mktemp("templates")) as running:
        yield running


def _seeded(stack: Stack, tenant: str) -> list[dict[str, Any]]:
    """Two of the templates Ops AI ships, as the team's publisher adds them."""
    shipped = [json.loads((SHIPPED / f"{name}.json").read_text()) for name in ("loan-proposal", "monthly-report")]
    stack.files(tenant, "POST", f"{TEMPLATES}/import", who="publisher", json={"templates": shipped})
    return shipped


def _names(said: dict[str, Any]) -> list[str]:
    return sorted(t["id"] for t in said["templates"])


def test_templates_are_read_only_for_a_person_who_may_make_a_document(stack: Stack, tenant: str) -> None:
    """T1."""
    _seeded(stack, tenant)
    for step, (who, tool, asked) in enumerate(
        (who, tool, asked)
        for who in (None, "reader", "clerk")
        for tool, asked in (("find_templates", {}), ("create_document", ASK))
    ):
        refused = stack.call(tenant, tool, asked, who=who, step=step + 1)
        assert not refused.ok and "Loan proposal" not in refused.text.replace(ASK["title"], ""), (who, refused.text)
    other = stack.call(tenant, "find_templates", {}, team=OTHER_TEAM)
    assert other.ok and other.said["templates"] == [], other.text

    def sent(method: str, path: str, who: str | None, **body: Any) -> int:
        token = service_token(
            SIGNERS["tools"],
            service="tools",
            audience="files",
            tenant_id=tenant,
            team_id=TEAM,
            scopes=["files:letters"],
        )
        headers = {"Authorization": f"Bearer {token}"}
        if who:
            headers["X-Acting-For"] = person_token(who, tenant, TEAM, audience="files", act="service:tools")
        url = f"{stack.files_url}{TEMPLATES}{path}"
        return httpx.request(method, url, headers=headers, timeout=30, **body).status_code

    assert [sent("GET", "", who) for who in (None, "reader", "writer")] == [403, 403, 200]
    assert [sent("POST", f"/{LOAN}/compose", who, json={}) for who in (None, "reader", "writer")] == [403, 403, 200]
    # A service changes no template, also for a person who may.
    named: dict[str, Any] = {"json": {"name": "Ours", "baseVersion": 1}}
    changes: list[tuple[str, str, dict[str, Any]]] = [
        ("PATCH", f"/{LOAN}", named),
        ("DELETE", f"/{LOAN}?version=1", {}),
        ("GET", f"/{LOAN}/source", {}),
    ]
    assert [sent(method, path, "publisher", **more) for method, path, more in changes] == [403] * 3
    assert stack.items(tenant) == []


def test_a_document_started_from_a_template_is_the_templates_and_says_what_to_fill(stack: Stack, tenant: str) -> None:
    """T2. One search, one start and one edit, with no read between them."""
    _seeded(stack, tenant)
    found = stack.call(tenant, "find_templates", {"search": "loan proposal"})
    assert found.ok and _names(found.said) == [LOAN], found.text
    assert {"id", "name", "kind", "description"} == set(found.said["templates"][0]), found.text

    made = stack.call(tenant, "create_document", ASK, step=2)
    assert made.ok, made.text
    stored = stack.stored(tenant, made.said["id"])
    # As a person makes one from the same template on the screen.
    composed = stack.files(tenant, "POST", f"{TEMPLATES}/{LOAN}/compose", json={})
    by_hand = stack.files(tenant, "POST", WRITTEN, json=composed)
    ids = ("id", "parent", "origin")
    told, meant = (
        [{k: v for k, v in piece.items() if k not in ids} for piece in doc["pieces"]] for doc in (stored, by_hand)
    )
    assert told == meant
    alike = ("kind", "page", "theme", "fields")
    assert {k: stored[k] for k in alike} == {k: by_hand[k] for k in alike}
    assert stored["title"] == ASK["title"]
    sent = next(s for s in stack.edge.sent if s.method == "POST" and s.path == WRITTEN)
    assert (sent.person["email"], sent.body["typeId"]) == (email("writer"), LOAN)

    left = made.said["toFill"]
    assert left["count"] == stored["toFill"]["count"] and "client" in left["values"], made.text
    assert made.said["fill"] and {p["id"] for p in made.said["pieces"]} == {p["id"] for p in stored["pieces"]}
    values = {"client": "Alder Street Bakery LLC", "amount": "480000"}
    edit = {"id": made.said["id"], "baseRevision": made.said["revision"], "values": values}
    filled = stack.call(tenant, "edit_document", edit, step=3)
    assert filled.ok, filled.text
    assert stack.stored(tenant, made.said["id"])["fields"]["client"] == values["client"]


def test_a_search_that_finds_nothing_lists_what_the_team_has(stack: Stack, tenant: str) -> None:
    """T3."""
    shipped = _seeded(stack, tenant)
    said = stack.call(tenant, "find_templates", {"search": "offer for a bakery that wants new ovens"})
    assert said.ok and _names(said.said) == sorted(t["id"] for t in shipped), said.text
    assert "None matches" in said.said["note"], said.text


def test_a_second_try_at_the_message_goes_on_in_the_document_it_started(stack: Stack, tenant: str) -> None:
    """T4."""
    _seeded(stack, tenant)
    first = stack.call(tenant, "create_document", ASK, message="m_ask", nth=1)
    anew = {**ASK, "title": "Offer to the bakery"}
    again = stack.call(tenant, "create_document", anew, message="m_ask", nth=1, turn="turn_2", run="run_2", step=2)
    assert first.ok and again.ok and first.said["id"] == again.said["id"], again.text
    assert len(stack.items(tenant)) == 1
    assert "exists already" in again.said["note"] and "client" in again.said["toFill"]["values"], again.text


def test_a_template_that_is_gone_makes_nothing(stack: Stack, tenant: str) -> None:
    """T5. The first is told apart from a missing document."""
    _seeded(stack, tenant)
    gone = stack.call(tenant, "create_document", {**ASK, "template": "tpl_never"})
    assert not gone.ok and "find_templates" in gone.text, gone.text
    neither = stack.call(tenant, "create_document", {"title": "Untitled"}, step=2)
    assert not neither.ok and "kind" in neither.text, neither.text
    assert stack.items(tenant) == []


def test_parts_sent_beside_a_template_leave_the_template_as_it_is(stack: Stack, tenant: str) -> None:
    """T6. The document is the template's, and the assistant is told its parts are not in it."""
    _seeded(stack, tenant)
    parts = [{"kind": "text", "text": "Our own words."}]
    both = stack.call(tenant, "create_document", {**ASK, "pieces": parts})
    assert both.ok, both.text
    stored = stack.stored(tenant, both.said["id"])
    assert "Our own words." not in json.dumps(stored["pieces"])
    assert "edit_document" in both.said["notUsed"] and "client" in both.said["toFill"]["values"], both.text


def _offer(stack: Stack, tenant: str, who: str) -> str:
    """A document of `who`'s own, with a fact whose value is also typed out in the text."""
    pieces = [{"kind": "text", "text": "Offer to Alder Street Bakery."}]
    body: dict[str, Any] = {"kind": "document", "title": "Offer", "turnId": "turn_0", "pieces": pieces}
    return stack.files(tenant, "POST", WRITTEN, who=who, json=body)["id"]


def _offered(stack: Stack, tenant: str) -> list[str]:
    return [t["name"] for t in stack.files(tenant, "GET", TEMPLATES, who="publisher")["data"]]


def test_only_a_person_who_may_publish_saves_a_template(stack: Stack, tenant: str) -> None:
    """T7. files-service decides by the person's own right, whatever the tool let through."""
    own = {who: _offer(stack, tenant, who) for who in ("writer", "publisher")}
    asked = {"name": "Offer letter", "document": "Offer"}
    refused = stack.call(tenant, "save_as_template", asked, who="writer", confirmed=True)
    assert not refused.ok and refused.said["code"] == "role_required", refused.text

    def sent(who: str | None, **body: Any) -> int:
        token = service_token(
            SIGNERS["tools"],
            service="tools",
            audience="files",
            tenant_id=tenant,
            team_id=TEAM,
            scopes=["files:letters"],
        )
        headers = {"Authorization": f"Bearer {token}"}
        if who:
            headers["X-Acting-For"] = person_token(who, tenant, TEAM, audience="files", act="service:tools")
        url = f"{stack.files_url}{WRITTEN}/{own[who or 'publisher']}/save-as-template"
        return httpx.post(url, json={"name": f"By {who}", **body}, headers=headers, timeout=30).status_code

    assert [sent(None), sent("writer")] == [403, 403] and _offered(stack, tenant) == []
    assert sent("publisher") == 201 and _offered(stack, tenant) == ["By publisher"]
    # Writing over a template and keeping typed values are for the person's own hand, on the document's page.
    (held,) = stack.files(tenant, "GET", TEMPLATES, who="publisher")["data"]
    over = {"id": held["id"], "baseVersion": held["version"]}
    assert [sent("publisher", replaces=over), sent("publisher", name="Kept", confirm=True)] == [403, 403]
    assert _offered(stack, tenant) == ["By publisher"]
    path = f"{WRITTEN}/{own['publisher']}/save-as-template"
    theirs = {"name": "Their own", "replaces": over, "confirm": True}
    stack.files(tenant, "POST", path, who="publisher", json=theirs)
    assert _offered(stack, tenant) == ["Their own"]


def test_a_template_is_saved_only_after_the_person_said_yes(stack: Stack, tenant: str) -> None:
    """T8."""
    doc = _offer(stack, tenant, "publisher")
    asked = {"name": "Offer letter", "document": "offer"}

    def save(arguments: dict[str, Any], step: int, *, confirmed: bool = True) -> Any:
        return stack.call(tenant, "save_as_template", arguments, who="publisher", step=step, confirmed=confirmed)

    assert stack.tools(tenant)["save_as_template"]["requiresApproval"] is True
    unasked = save(asked, 1, confirmed=False)
    assert not unasked.ok and _offered(stack, tenant) == [], unasked.text
    saved = save(asked, 2)
    assert saved.ok and saved.said["name"] == "Offer letter" and _offered(stack, tenant) == ["Offer letter"], saved.text
    taken = save(asked, 3)
    assert not taken.ok and "another name" in taken.said["error"], taken.text

    client = {"op": "setField", "name": "client", "value": "Alder Street Bakery", "label": "Client"}
    stack.files(
        tenant,
        "POST",
        f"{WRITTEN}/{doc}/edits",
        who="publisher",
        json={"baseRevision": 1, "ops": [client], "sittingId": "sit_1"},
    )
    typed = save({**asked, "name": "Second offer"}, 4)
    assert not typed.ok and "Client" in typed.said["error"] and len(_offered(stack, tenant)) == 1, typed.text
    # A title two documents have, or none, saves nothing.
    _offer(stack, tenant, "publisher")
    two, none = save({**asked, "name": "Third"}, 5), save({**asked, "document": "Quote"}, 6)
    assert (two.said["code"], none.said["code"]) == ("several_titled", "not_found"), two.text + none.text
    assert len(_offered(stack, tenant)) == 1
