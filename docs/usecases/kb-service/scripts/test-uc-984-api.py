"""uc-984, api layer: docs/usecases/kb-service/staff-ask-a-knowledge-base-about.md. Runs on staging only, as its role
accounts in their one team, with the real model and real reading; it makes a base, files and an agent under the name
`uc984` and deletes them at the end, also when a step fails. Each check is what the person sees, not a status code:
the fact in the answer, the page in the citation, the reason in plain words.

    OPS_USECASE_BASE_URL=https://<staging> OPS_USECASE_STAGING_HOST=<staging host> uv run python <this file>"""

from __future__ import annotations

import hashlib
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import real_documents as docs
from deployed_guard import STAGING_HOST_VAR, host_refusal
from usecase_harness import ROOT, check, finish

sys.path.insert(0, str(ROOT / "deploy" / "fly"))
import role_accounts  # noqa: E402

BASE = os.environ.get("OPS_USECASE_BASE_URL", "").rstrip("/")
if refused := host_refusal(BASE, os.environ.get(STAGING_HOST_VAR)):
    raise SystemExit(f"FAIL uc-984 runs on staging only: {refused}")
ACCOUNTS = role_accounts.read_env(role_accounts.roles_file())


class Person:
    """One role account, signed in once; every call is in the roles team."""

    def __init__(self, role: str) -> None:
        who = role_accounts.deployed_account(ACCOUNTS, role)
        if who is None:
            raise SystemExit(f"FAIL uc-984 needs the {role} account in {role_accounts.roles_file()}")
        self.http = httpx.Client(base_url=f"{BASE}/api", timeout=240)
        session = self.http.post("/platform/v1/auth/sign-in", json={"email": who.email, "password": who.password})
        session.raise_for_status()
        body = session.json()["data"]
        self.id = body["principal"]["sub"]
        self.http.headers.update({"Authorization": f"Bearer {body['token']}", "X-Team-Id": who.team})

    def call(self, method: str, path: str, **kw: Any) -> httpx.Response:
        return self.http.request(method, path, **kw)

    def data(self, method: str, path: str, **kw: Any) -> Any:
        res = self.call(method, path, **kw)
        if res.status_code >= 300:
            raise SystemExit(f"FAIL setup {method} {path} answered {res.status_code}: {res.text[:300]}")
        return res.json().get("data")


def upload(who: Person, name: str, body: bytes, mime: str) -> str:
    ticket = who.data("POST", "/files/v1/files/uploads", json={
        "name": name, "size": len(body), "mime": mime, "purpose": "knowledge_source",
        "digest": hashlib.sha256(body).hexdigest(),
    })
    who.call("PUT", ticket["uploadUrl"].removeprefix(f"{BASE}/api"), content=body, headers={"Content-Type": mime})
    # Files keeps one copy per team: the same bytes uploaded again come back as the file already held.
    done = who.data("POST", f"/files/v1/files/uploads/{ticket['fileId']}/complete")
    return str(done["file"]["id"])


def documents(who: Person, kb: str) -> dict[str, dict[str, Any]]:
    return {d["path"]: d for d in who.data("GET", f"/kb/v1/knowledge-bases/{kb}/documents")["data"]}


def settled(who: Person, kb: str, names: set[str]) -> dict[str, dict[str, Any]]:
    """Waits until every named file is indexed or failed, as the Documents tab would show it."""
    for _ in range(40):
        rows = documents(who, kb)
        if all(rows.get(n, {}).get("status") in ("indexed", "failed") for n in names):
            return rows
        time.sleep(5)
    return documents(who, kb)


def ask(who: Person, kb: str, question: str) -> dict[str, Any]:
    """The Test sheet's question: the answer a person reads and its citations."""
    return who.data("POST", f"/kb/v1/knowledge-bases/{kb}/query", json={"question": question})


builder, chat_user = Person("builder"), Person("chat_user")
made: list[tuple[str, str]] = []
try:
    kb = builder.data("POST", "/kb/v1/knowledge-bases", json={"name": "uc984 Harbor policies", "owner": builder.id})["id"]
    made.append(("DELETE", f"/kb/v1/knowledge-bases/{kb}"))
    other = builder.data("POST", "/kb/v1/knowledge-bases", json={"name": "uc984 Facilities", "owner": builder.id})["id"]
    made.append(("DELETE", f"/kb/v1/knowledge-bases/{other}"))
    builder.data("POST", f"/kb/v1/knowledge-bases/{other}/pages", json={"title": "Staff parking", "text": "The staff parking garage door code is 4471."})
    files = {
        "travel-expense-policy.pdf": (docs.policy(), "application/pdf"),
        "branch-notice-scan.pdf": (docs.scanned_notice(), "application/pdf"),
        "member-support-faq.txt": (docs.faq(), "text/plain"),
        "salary-bands-locked.pdf": (docs.locked_pdf(), "application/pdf"),
        "blank-scan.pdf": (docs.blank_scan(), "application/pdf"),
    }
    ids = [upload(builder, name, body, mime) for name, (body, mime) in files.items()]
    made += [("DELETE", f"/files/v1/files/{i}") for i in ids]
    builder.data("POST", f"/kb/v1/knowledge-bases/{kb}/documents", json={"fileIds": ids})
    rows = settled(builder, kb, set(files))

    # 1 A document is listed and cited by a name a person recognises, not the PDF's leftover metadata title.
    policy = rows.get("travel-expense-policy.pdf", {})
    check("1 the policy PDF is listed by its file name, not '(anonymous)'", policy.get("title") not in ("", "(anonymous)", None), policy.get("title"))

    # 2 A rate in a table on page 4: the answer carries the figure and cites page 4.
    meal = ask(builder, kb, "What is the dinner allowance for a trip to Lisbon?")
    cite = (meal["citations"] or [{}])[0]
    check("2 the table question is answered with $52 and cites page 4", "$52" in meal["answer"] and cite.get("page") == 4, {"answer": meal["answer"][:200], "cite": cite})

    # 3 A rule on page 30, asked in a person's own words rather than the policy's.
    hotel = ask(builder, kb, "What is the nightly hotel limit for a conference in Europe?")
    check("3 a question in everyday words finds the page-30 rule: 265 euros, page 30", "265" in hotel["answer"] and any(c.get("page") == 30 for c in hotel["citations"]), {"answer": hotel["answer"][:200], "lanes": hotel.get("lanes")})

    # 4 One answer in a 200-question FAQ: the answer a person reads holds it, not only the passage behind it.
    dispute = ask(builder, kb, "How do I dispute a charge from a foreign merchant?")
    check("4 the FAQ answer gives the number to call, 1-800-555-0173", "1-800-555-0173" in dispute["answer"], dispute["answer"][:300])

    # 5 A scanned page with no text layer is read and cited.
    scan = ask(builder, kb, "What time does the Elm Street branch close on weekdays?")
    check("5 the scanned notice answers 4:30 PM and cites page 1", "4:30" in scan["answer"] and any(c.get("page") == 1 for c in scan["citations"]), scan["answer"][:200])

    # 6 and 7 A file that cannot be read says why, in words that tell the person what to do.
    locked = rows.get("salary-bands-locked.pdf", {})
    check("6 a password-protected PDF says it is protected by a password", locked.get("status") == "failed" and "password" in str(locked.get("error", "")).lower(), locked.get("error"))
    blank = rows.get("blank-scan.pdf", {})
    reason = str(blank.get("error", ""))
    check("7 a blank scan's reason is plain words with no internal code", blank.get("status") == "failed" and reason != "" and "_" not in reason.split(":", maxsplit=1)[0], reason)

    # 8 A new version of the policy changes the answer.
    new = upload(builder, "travel-expense-policy.pdf", docs.policy(cap=290), "application/pdf")
    made.append(("DELETE", f"/files/v1/files/{new}"))
    builder.data("POST", f"/kb/v1/knowledge-bases/{kb}/documents", json={"fileIds": [new]})
    for _ in range(24):
        after = ask(builder, kb, "What is the conference lodging cap outside the United States?")
        if "290" in after["answer"]:
            break
        time.sleep(5)
    check("8 after the new version the answer says 290 euros and cites v2", "290" in after["answer"] and "265" not in after["answer"] and {c.get("version") for c in after["citations"]} == {"v2"}, after["citations"][:1])

    # 9 A chat user may not view knowledge: search is refused, so reading the same text another way is refused too.
    refused = chat_user.call("POST", "/kb/v1/knowledge-bases/search", json={"kbIds": [kb], "question": "lodging cap"})
    pieces = chat_user.call("GET", f"/kb/v1/items/{policy.get('id')}/chunks")
    check("9 a chat user, refused search, cannot read the policy's text either", refused.status_code == 403 and pieces.status_code == 403, (refused.status_code, pieces.status_code))

    # 10 and 11 An agent given only this base answers from it with the fact, and never from the other base.
    model = builder.data("GET", "/agents/v1/model-aliases")[0]["name"]
    agent = builder.data("POST", "/agents/v1/agents", json={"name": "uc984 Policy helper", "role": "Answers staff questions from the travel policy", "model": model})
    made.append(("DELETE", f"/agents/v1/agents/{agent['id']}"))
    builder.data("PATCH", f"/agents/v1/agents/{agent['id']}", json={"collections": [kb], "allTeamKnowledgeBases": False, "baseVersion": agent["version"], "baseDigest": agent["digest"]})
    reply = builder.data("POST", f"/agents/v1/agents/{agent['id']}/test", json={"message": "What is the dinner allowance for a trip to Lisbon?"})
    check("10 the agent's reply states $52 and cites page 4", "$52" in reply["reply"] and any(c.get("page") == 4 for c in reply["citations"]), {"reply": reply["reply"][:200], "model": reply.get("model")})
    wider = builder.call("POST", "/agents/chat/threads", json={"agentId": agent["id"], "kbIds": [other]})
    check("11 a chat cannot add a base the agent was not given", wider.status_code == 422, wider.text[:200])
finally:
    # Agents, then bases, then the sources a deleted base leaves behind, then files: a file a source still reads
    # refuses deletion (409).
    order = ("/agents/", "/kb/v1/knowledge-bases/", "/kb/v1/sources/", "/files/")
    sources = builder.call("GET", "/kb/v1/sources", params={"limit": 200}).json().get("data") or {}
    made += [("DELETE", f"/kb/v1/sources/{s['id']}") for s in sources.get("data", []) if s.get("name", "").startswith("uc984")]
    for method, path in sorted(made, key=lambda m: next(i for i, o in enumerate(order) if m[1].startswith(o))):
        res = builder.call(method, path)
        if res.status_code >= 300 and res.status_code != 404:
            print(f"LEFTOVER {method} {path} answered {res.status_code}: {res.text[:200]}")
finish()
