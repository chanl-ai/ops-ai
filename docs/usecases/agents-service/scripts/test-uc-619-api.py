# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-619 A new team's assistant answers from its knowledge and files, api layer:
docs/usecases/agents-service/a-new-team-s-assistant-answers.md.

Own services on a fresh database: platform-service (its relay delivering to this run's tools and agents), tools-service,
agents-service on the scripted model, kb-service with files-service and documents-service. A workspace admin makes a
team through platform-service; nothing seeds it. Its built-in apps and its Ops Assistant arrive through the
team.created event before anyone opens the team, and its assistant then searches the team's knowledge base and reads
its file through the tool gateway. No real model is called."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import tempfile
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from steps import required
from usecase_harness import (
    in_team,
    pg_url,
    AGENTS_PORT,
    PLATFORM_INTERNAL_PORT,
    PLATFORM_PORT,
    agents,
    bearer,
    check,
    data,
    finish,
    kb,
    platform,
    signed_in,
    sse,
    tools,
    until,
)

ANSWER = "A cardholder has 120 days from the statement date to file a chargeback."
# Unique per run, so a database a run reuses never answers "already invited".
RUN = secrets.token_hex(3)
BUILT_IN = ("builtin:document-types", "builtin:files", "builtin:knowledge", "builtin:mailboxes")
NOTE = "Claims desk handover: call back Mrs Okoye about claim CLM-4410 before Friday."


def upload(files_url: str, team: str, name: str, body: bytes, *, mime: str, purpose: str) -> str:
    with httpx.Client(base_url=files_url, headers=in_team(team), timeout=60) as f:
        meta = {"name": name, "size": len(body), "mime": mime, "purpose": purpose}
        ticket = data(f.post("/v1/files/uploads", json={**meta, "digest": hashlib.sha256(body).hexdigest()}))
        f.put(ticket["uploadUrl"], headers=ticket.get("headers") or {}, content=body).raise_for_status()
        return str(data(f.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))["file"]["id"])


def say(api: httpx.Client, team: str, thread: str, text: str) -> list[dict[str, Any]]:
    res = api.post(
        f"/chat/threads/{thread}/messages",
        json={"content": text},
        headers={"X-Team-Id": team, "Accept": "text/event-stream"},
        timeout=120,
    )
    return sse(res.text) if res.status_code == 200 else [{"type": "error", "status": res.status_code, "text": res.text}]


def ended(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e["call"] for e in events if e.get("type") == "tool_end" and e["call"].get("name") == name]


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc619-") as tmp,
        kb(Path(tmp) / "files", documents_env={"OPS_LOG_LEVEL": "info"}) as knowledge,
        tools(
            {
                "OPS_KB_URL": str(knowledge.base_url).rstrip("/"),
                "OPS_FILES_URL": knowledge.files_url,
                "OPS_DOCUMENTS_URL": knowledge.documents_url,
            }
        ) as gw,
        agents(gateway_url=str(gw.base_url).rstrip("/"), kb_url=str(knowledge.base_url).rstrip("/")) as api,
        platform(env={"OPS_AGENTS_URL": f"http://127.0.0.1:{AGENTS_PORT}"}) as (people, _),
    ):
        # 1. A workspace admin makes a team; nothing else is done in it.
        # Wanjiru Kamau, the dev seed's workspace admin.
        owner = bearer(signed_in(people, "w.kamau@harborpine.example"))
        made = people.post(
            "/v1/settings/teams", json={"name": "Claims desk", "admin": "p.shah@harborpine.example"}, headers=owner
        )
        team = str((data(made) or {}).get("id") or "team_missing") if made.status_code == 201 else "team_missing"
        check("1 the workspace admin makes the Claims desk team (201)", made.status_code == 201, made.text[:200])
        on = in_team(team)

        # 2. Before anyone opens it, the team has its built-in apps and its Ops Assistant, from team.created.
        def provisioned() -> tuple[list[str], str] | None:
            # A built-in app has its own menu, not a card on the Apps grid (2026-11-01); its page answers.
            pages = {a: gw.get(f"/v1/apps/{a}", headers=on) for a in BUILT_IN}
            built = sorted(a for a, r in pages.items() if r.status_code == 200 and (data(r) or {}).get("tools"))
            default = (data(api.get("/v1/chat/default-agent", headers=on)) or {}).get("agentId")
            return (built, str(default)) if len(built) == 4 and default else None

        got = until(provisioned, timeout=60) or ([], "")
        check(
            "2 the new team has its four built-in apps and its Ops Assistant as its default, from the event alone",
            got[0] == ["builtin:document-types", "builtin:files", "builtin:knowledge", "builtin:mailboxes"]
            and got[1].startswith("ag_ops_"),
            got,
        )

        # 3. The team's knowledge base and its file, put there by a person of the team.
        with httpx.Client(base_url=str(knowledge.base_url), headers=on, timeout=120) as k:
            base = data(
                k.post("/v1/knowledge-bases", json={"name": "Card claims", "owner": "j.richardson@harborpine.example"})
            )
            source = data(k.post("/v1/sources", json={"type": "file", "name": "Claims rules", "kbIds": [base["id"]]}))
            doc = upload(
                knowledge.files_url, team, "chargebacks.md", f"# Chargebacks\n\n## Time limits\n\n{ANSWER}\n".encode(),
                mime="text/markdown", purpose="knowledge_source",
            )  # fmt: skip
            k.post(f"/v1/sources/{source['id']}/files", json={"fileIds": [doc]})
            synced = data(k.post(f"/v1/sources/{source['id']}/sync")) or {}
        upload(knowledge.files_url, team, "handover.txt", NOTE.encode(), mime="text/plain", purpose="case_attachment")
        check(
            "3 the team's knowledge base holds the rules",
            int((synced.get("counts") or {}).get("upserted") or 0) >= 1,
            synced,
        )

        # 4. The assistant answers from the knowledge base through search_knowledge.
        thread = required(api.post("/chat/threads", json={"kbIds": []}, headers=on), "/chat/threads")
        searched = say(
            api, team, str(thread.get("id")), 'call search_knowledge {"query": "How long to file a chargeback?"}'
        )
        found = ended(searched, "search_knowledge")
        check(
            "4 the team's assistant searches its knowledge base through the gateway and gets the rule",
            thread.get("agentId") == got[1] and bool(found) and ANSWER in json.dumps(found[0].get("output")),
            {"agent": thread.get("agentId"), "calls": found[:1], "events": [e.get("type") for e in searched][-6:]},
        )

        # 5. It reads the team's file through read_file.
        read = say(api, team, str(thread.get("id")), 'call read_file {"file": "handover.txt"}')
        text = ended(read, "read_file")
        check(
            "5 the assistant reads the team's file through the gateway",
            bool(text) and NOTE in json.dumps(text[0].get("output")),
            {"calls": text[:1], "events": [e.get("type") for e in read][-6:]},
        )
    from_chat()
    finish()


def asked(api: httpx.Client, who: dict[str, str], email: str, role: str) -> tuple[str, dict[str, Any]]:
    """`who` asks the team's assistant, in a new chat, to invite `email` as `role`: the thread, and the card the invite
    waits on with the address its answer goes to; no card, an empty one."""
    thread = str(required(api.post("/chat/threads", json={"kbIds": []}, headers=who), "/chat/threads").get("id"))
    wanted = json.dumps({"emails": [email], "role": role})
    res = api.post(
        f"/chat/threads/{thread}/messages",
        json={"content": f"call invite_people {wanted}"},
        headers={**who, "Accept": "text/event-stream"},
        timeout=120,
    )
    for e in sse(res.text) if res.status_code == 200 else []:
        if e.get("type") == "widget" and e["widget"].get("kind") == "approval":
            message = next(x["messageId"] for x in sse(res.text) if x.get("messageId"))
            return thread, {**e["widget"], "at": f"/chat/threads/{thread}/messages/{message}/widgets/{e['widget']['id']}"}
    return thread, {"none": res.text[-400:]}


def allowed(api: httpx.Client, who: dict[str, str], thread: str, card: dict[str, Any]) -> dict[str, Any]:
    """`who` answers the card with Allow; the invite's call as the chat then shows it."""
    answered = api.post(f"{card.get('at')}/actions", json={"type": "approve"}, headers=who, timeout=120)
    messages = (data(api.get(f"/chat/threads/{thread}", headers=who)) or {}).get("messages") or []
    calls = [c for m in messages for c in m.get("toolCalls") or [] if c.get("name") == "invite_people"]
    return {"answered": answered.status_code, "said": answered.text[:300], **(calls[-1] if calls else {})}


def members(people: httpx.Client, who: dict[str, str]) -> dict[str, tuple[str, str]]:
    """The team's people and invites as `who` reads them on the Access page: status and role by email."""
    got = data(people.get("/v1/settings/members", params={"pageSize": 50}, headers=who)) or {}
    return {str(m["email"]): (str(m["status"]), str(m["role"])) for m in got.get("data") or []}


def member_id(people: httpx.Client, who: dict[str, str], email: str) -> str | None:
    """The member id of `email`, read as the chat's card reads the addresses: from the team's people, as `who`."""
    got = data(people.get("/v1/settings/members", params={"pageSize": 50}, headers=who)) or {}
    return next((str(m["id"]) for m in got.get("data") or [] if m["email"] == email), None)


def joined(people: httpx.Client, admin: dict[str, str], email: str, role: str) -> dict[str, Any]:
    """A person the admin invited on the Access page, who opened their link: their session, and their member id."""
    invited = people.post("/v1/settings/members/invite", json={"emails": [email], "role": role}, headers=admin)
    made = required(invited, "/v1/settings/members/invite")["invites"][0]
    opened = people.post(f"/v1/invites/{made['token']}/accept", json={"name": email.split("@")[0]})
    return {**required(opened, "/v1/invites/accept"), "member": made["memberId"]}


async def _tables_holding(pattern: str) -> list[str]:
    db = await asyncpg.connect(pg_url(driver="postgresql"))
    try:
        names = [r[0] for r in await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
        found = {n: await db.fetchval(f'SELECT count(*) FROM "{n}" t WHERE t::text ~ $1', pattern) for n in names}
    finally:
        await db.close()
    return sorted(n for n, rows in found.items() if rows)


def tables_holding(text: str, more: str = "") -> list[str]:
    """The tables of every service with a row that holds `text` followed by the pattern `more`: as text, or in the
    bytes a chat's saved state is kept in, which PostgreSQL shows as hex."""
    return asyncio.run(_tables_holding(f"{text}{more}|{text.encode().hex()}"))


def from_chat() -> None:
    """An admin invites a person from chat, on services that verify platform-service's sign-in as an install runs
    them: the assistant asks first, and only a person who may invite on the Access page may do it here."""
    signed = {
        "OPS_AUTH_MODE": "platform",
        "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
        "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
    }
    with (
        tempfile.NamedTemporaryFile("r", prefix="uc-619-model-") as sent,
        platform() as (people, _),
        tools(signed) as gw,
        agents(gateway_url=str(gw.base_url).rstrip("/"), env=signed | {"OPS_USECASE_MODEL_REQUESTS": sent.name}) as api,
    ):
        owner = bearer(signed_in(people, "w.kamau@harborpine.example"))
        desk = {"name": f"Loans desk {RUN}", "admin": "p.shah@harborpine.example"}
        made = people.post("/v1/settings/teams", json=desk, headers=owner)
        team = str((data(made) or {}).get("id") or "team_missing") if made.status_code == 201 else "team_missing"

        def priya_now() -> dict[str, str]:
            # A session names the teams and roles of its sign-in, so she signs in again when the team changed.
            return bearer(signed_in(people, "p.shah@harborpine.example"), team)

        priya = priya_now()
        # The team's assistant and its tools arrive from the team.created event.
        until(lambda: (data(api.get("/v1/chat/default-agent", headers=priya)) or {}).get("agentId"), timeout=60)
        until(lambda: gw.get("/v1/apps/builtin:workspace", headers=priya).status_code == 200, timeout=60)
        email = f"n.osei.{RUN}@harborpine.example"
        thread, card = asked(api, priya, email, "reviewer")
        check(
            "6 the assistant's invite waits for the admin's yes, and nobody is invited yet",
            card.get("state") == "pending" and email not in members(people, priya),
            card,
        )
        call = allowed(api, priya, thread, card)
        listed = members(people, priya).get(email)
        check(
            "7 after the admin's yes the person is on the Access page as invited, as Reviewer",
            call.get("status") == "success" and listed == ("invited", "approver"),
            {"listed": listed, "status": call.get("status"), "answered": call["answered"]},
        )
        answer = call.get("output") or {}
        given = sent.read()
        kept, named = tables_holding("inv_", "[A-Za-z0-9_-]{20}"), tables_holding("notInvited")
        check(
            "8 the answer names the role and who was invited, by member id beside a masked email, and no service, chat or "
            "model request holds an invite's link",
            answer.get("role") == "Reviewer"
            and [i.get("memberId") for i in answer.get("invited") or []] == [member_id(people, priya, email)]
            and email not in json.dumps(call)
            and answer.get("notInvited") == []
            and "notInvited" in given
            and "inv_" not in given
            and {"gateway_calls", "graph_runs", "thread_events"} <= set(named)
            and kept == [],
            {"answer": answer, "link in": kept, "answer in": named, "model": len(given)},
        )
        log = data(people.get("/v1/audit", params={"pageSize": 50}, headers=priya)) or {}
        invites = [e for e in log.get("data") or [] if e.get("action") == "member.invite"]
        check(
            "9 the audit log names the admin who asked, not the service that made the call",
            len(invites) == 1 and "p.shah@harborpine.example" in json.dumps(invites),
            invites,
        )

        def renewed(session: dict[str, Any]) -> dict[str, str]:
            # A session is refused once its team's people change, and renewing it reads the person's roles again.
            again = people.post("/v1/auth/refresh", json={"refreshToken": session["refreshToken"]})
            session.update(required(again, "/v1/auth/refresh"))
            return bearer(session, team)

        def refused(call: dict[str, Any]) -> bool:
            """The Access page's own refusal of a person who may not invite, in its words, and nobody on the list."""
            error = (call.get("output") or {}).get("error") or {}
            said = "Your role cannot invite people to this team; an Admin can." in json.dumps(error)
            return error.get("code") == "admin_required" and said and wanted not in members(people, priya)

        wanted = f"a.friend.{RUN}@harborpine.example"
        viewer = joined(people, priya, f"v.mensah.{RUN}@harborpine.example", "viewer")
        second = joined(people, priya_now(), f"d.bello.{RUN}@harborpine.example", "admin")
        priya = priya_now()
        thread, card = asked(api, renewed(viewer), wanted, "admin")
        by_admin = api.post(f"{card.get('at')}/actions", json={"type": "approve"}, headers=priya, timeout=120)
        code = (by_admin.json().get("error") or {}).get("code")
        call = allowed(api, renewed(viewer), thread, card)
        check(
            "10 a viewer's invite: an admin cannot say yes for them, their own yes is refused, and nobody is invited",
            code == "not_the_asker" and refused(call),
            {"by_admin": by_admin.text[:300], "call": call, "card": card},
        )

        thread, card = asked(api, renewed(second), wanted, "viewer")
        lowered = {"ids": [second["member"]], "role": "viewer"}
        required(people.post("/v1/settings/members/role", json=lowered, headers=priya), "/v1/settings/members/role")
        call = allowed(api, renewed(second), thread, card)
        check(
            "11 an admin made a viewer between the ask and the yes is refused, and nobody is invited",
            card.get("state") == "pending" and refused(call),
            {"card": card, "call": call},
        )

        key = {"name": f"Desk {RUN}", "scopes": ["read", "write"], "expiresInDays": 1}
        secret = required(people.post("/v1/api-keys", json=key, headers=priya_now()), "/v1/api-keys")["secret"]
        by_key = {"Authorization": f"Bearer {secret}", "X-Team-Id": team}
        body = {"emails": [wanted], "role": "viewer"}
        tries = {
            "chat": api.post("/chat/threads", json={"kbIds": []}, headers=by_key),
            "tool call": gw.post("/v1/calls", json={"tool": "invite_people", "input": body}, headers=by_key),
            "members": people.post("/v1/settings/members/invite", json=body, headers=by_key),
        }
        works = gw.get("/v1/tool-modules", headers=by_key).status_code
        check(
            "12 an API key that reads the team's tools is refused the chat, the tool and the Access page's invite",
            works == 200
            and all(r.status_code in (401, 403) for r in tries.values())
            and wanted not in members(people, priya_now()),
            {"reads": works, **{k: f"{r.status_code} {r.text[:200]}" for k, r in tries.items()}},
        )

        waiting = f"k.addo.{RUN}@harborpine.example"
        priya = priya_now()
        sent_before = people.post(
            "/v1/settings/members/invite", json={"emails": [waiting], "role": "viewer"}, headers=priya
        )
        first = required(sent_before, "/v1/settings/members/invite")["invites"][0]["token"]
        thread, card = asked(api, priya, waiting, "viewer")
        answer = allowed(api, priya, thread, card).get("output") or {}
        # The chat keeps the answer with emails masked; the assistant's model reads them.
        told = re.search(rf"{re.escape(waiting)}[^}}]*was invited before and hasn't joined yet", sent.read())
        opened = people.post(f"/v1/invites/{first}/accept", json={"name": "Kofi Addo"})
        check(
            "13 a person already invited is skipped, the answer says so and where a link is had, and theirs still works",
            [x.get("reason") for x in answer.get("notInvited") or []]
            == ["was invited before and hasn't joined yet"]
            and told is not None
            and "choose their role again" in str(answer.get("link"))
            and opened.status_code == 200,
            {"answer": answer, "told": told is not None, "opened": opened.text[:200]},
        )


if __name__ == "__main__":
    main()
