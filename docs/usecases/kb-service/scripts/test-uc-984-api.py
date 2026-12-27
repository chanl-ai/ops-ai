"""uc-984, api layer: docs/usecases/kb-service/staff-ask-a-knowledge-base-about.md. Runs on staging or a local stack, as
its role accounts in their one team, with real reading of real files; it makes a base, files and an agent under the
run's own name and `scratch()` deletes them at the end, also when a step fails. Each check is what the person sees, not a
status code: the fact and page in the passages a question reaches, the reason in plain words."""

from __future__ import annotations

import time
from typing import Any

import httpx
import real_documents as docs
from usecase_harness import check, client, data, finish, person, put_in_files, scratch


def listed(k: httpx.Client, kb: str) -> dict[str, dict[str, Any]]:
    return {d["path"]: d for d in data(k.get(f"/v1/knowledge-bases/{kb}/documents"))["data"]}


def settled(k: httpx.Client, kb: str, names: set[str]) -> dict[str, dict[str, Any]]:
    """Waits until every named file is indexed or failed, as the Documents tab would show it."""
    for _ in range(40):
        rows = listed(k, kb)
        if all(rows.get(n, {}).get("status") in ("indexed", "failed") for n in names):
            return rows
        time.sleep(5)
    return listed(k, kb)


def ask(k: httpx.Client, kb: str, question: str) -> dict[str, Any]:
    """The Test sheet's question: the answer a person reads and its citations."""
    return data(k.post(f"/v1/knowledge-bases/{kb}/query", json={"question": question}))


def reached(res: dict[str, Any], page: int | None, *words: str, title: str = "") -> bool:
    """Whether the question's passages hold a piece of `title` (when given) on `page` (when given) with every word."""
    return any(
        (page is None or p.get("page") == page) and (not title or title in str(p.get("title", ""))) and all(w in p.get("text", "") for w in words)
        for p in res.get("passages") or []
    )


def save_collections(ag: httpx.Client, agent_id: str, kb: str) -> None:
    """The agent's bases are saved on its spec: PATCH answers 422 `use_spec` for a behaviour field."""
    view = data(ag.get(f"/v1/agents/{agent_id}/spec"))
    spec = {**view["spec"], "collections": [kb], "allTeamKnowledgeBases": False}
    ag.put(f"/v1/agents/{agent_id}/spec", json={"spec": spec, "baseVersion": view["version"], "baseDigest": view["digest"]}).raise_for_status()


def main() -> None:
    with (
        scratch() as run,
        client("files", "builder", run) as fl,
        client("kb", "builder", run) as k,
        client("agents", "builder", run) as ag,
        client("kb", "chat_user") as cu,
    ):
        try:
            kb = data(k.post("/v1/knowledge-bases", json={"name": run.name("Harbor policies"), "owner": person("builder")}))["id"]
            other = data(k.post("/v1/knowledge-bases", json={"name": run.name("Facilities"), "owner": person("builder")}))["id"]
            k.post(f"/v1/knowledge-bases/{other}/pages", json={"title": "Staff parking", "text": "The staff parking garage door code is 4471."}).raise_for_status()
            files = {
                "travel-expense-policy.pdf": (docs.policy(), "application/pdf"),
                "branch-notice-scan.pdf": (docs.scanned_notice(), "application/pdf"),
                "member-support-faq.txt": (docs.faq(), "text/plain"),
                "salary-bands-locked.pdf": (docs.locked_pdf(), "application/pdf"),
                "blank-scan.pdf": (docs.blank_scan(), "application/pdf"),
            }
            ids = [put_in_files(fl, name, body, mime=mime) for name, (body, mime) in files.items()]
            k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": ids}).raise_for_status()
            rows = settled(k, kb, set(files))

            # 1 A document is listed and cited by a name a person recognises, not the PDF's leftover metadata title.
            policy = rows.get("travel-expense-policy.pdf", {})
            check("1 the policy PDF is listed by its file name, not '(anonymous)'", policy.get("title") not in ("", "(anonymous)", None), policy.get("title"))

            # 2 A rate in a table on page 4, asked in the table's own words (the keyword lane keeps a piece only when half the
            # question's words are in it, and the filler sentence on every page matches a question full of common words).
            dinner = ask(k, kb, "Daily meal allowance for dinner in Lisbon")
            check("2 the table question reaches page 4 with $52 [known red: only page 1 comes back, bugs-knowledge]", reached(dinner, 4, "$52"), [(p.get("page"), p.get("text", "")[:60]) for p in dinner.get("passages") or []])
            # 3 A rule on page 30. The meaning lane must have run and returned passages (3); the keyword lane keeps a piece
            # only when half the question's words are in it, so 3a asks in the piece's own nouns to reach page 30.
            hotel = ask(k, kb, "What is the conference lodging cap outside the United States?")
            lanes = hotel.get("lanes")
            check("3 the meaning search ran and returned passages", "meaning" in str(lanes) and bool(hotel.get("passages")), {"lanes": lanes, "passages": len(hotel.get("passages") or [])})
            hotel = ask(k, kb, "Conference lodging nightly cap in euros")
            check("3a the lodging question reaches page 30 with 265 euros [known red: only page 1 comes back, bugs-knowledge]", reached(hotel, 30, "265"), [(p.get("page"), p.get("text", "")[:60]) for p in hotel.get("passages") or []])
            # 4 and 5 One FAQ answer and a scanned page's closing time: both are what the answer says.
            fraud = ask(k, kb, "How do I dispute a charge from a foreign merchant?")
            check("4 the FAQ answer reaches the number to call, 1-800-555-0173", reached(fraud, None, "1-800-555-0173", title="member-support-faq"), [p.get("title") for p in fraud.get("passages") or []])
            closing = ask(k, kb, "What time does the Elm Street branch close on weekdays?")
            check("5 the scanned notice is read: 4:30 PM on page 1", reached(closing, 1, "4:30", title="branch-notice-scan"), [(p.get("title"), p.get("page")) for p in closing.get("passages") or []])
            # 6 and 7 A file that cannot be read says why, in words that tell the person what to do.
            locked = rows.get("salary-bands-locked.pdf", {})
            check("6 a password-protected PDF says it is protected by a password", locked.get("status") == "failed" and "password" in str(locked.get("error", "")).lower(), locked.get("error"))
            blank = rows.get("blank-scan.pdf", {})
            # Read by OCR a blank scan holds no words: indexed with a plain warning and no error class. With no OCR on the
            # install nobody looked at it, so it fails with a reason. Either way the words carry no internal code.
            reason = str(blank.get("error") or blank.get("warning") or "")
            looked = blank.get("status") == "indexed" and reason.startswith("No text was found") and not blank.get("errorClass")
            check(
                "7 a blank scan says in plain words why it has no text, with no internal code",
                (looked or (blank.get("status") == "failed" and reason != "")) and "_" not in reason.split(":", maxsplit=1)[0],
                {"status": blank.get("status"), "reason": reason},
            )

            # 8 A new version of the policy changes what page 30 says.
            newer = put_in_files(fl, "travel-expense-policy.pdf", docs.policy(290))
            k.post(f"/v1/knowledge-bases/{kb}/documents", json={"fileIds": [newer]}).raise_for_status()
            settled(k, kb, {"travel-expense-policy.pdf"})
            moved = ask(k, kb, "Conference lodging nightly cap in euros")
            text = " ".join(p.get("text", "") for p in moved.get("passages") or [] if p.get("page") == 30)
            check("8 after the new version page 30 says 290 euros and not 265, from v2 [known red: only page 1 comes back, bugs-knowledge]", "290" in text and "265" not in text and reached(moved, 30, "290") and any(p.get("version") == "v2" for p in moved["passages"]), [(p.get("page"), p.get("version")) for p in moved.get("passages") or []])
            # 9 A chat user may not view knowledge: search is refused, so reading the same text another way is refused too.
            # The chunks route follows search's access check, also inside the same team (it answered 200 there before #480).
            refused = cu.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": "lodging cap"})
            pieces = cu.get(f"/v1/items/{policy.get('id')}/chunks")
            check("9 a chat user, refused search, cannot read the policy's text either", refused.status_code == 403 and pieces.status_code == 403, (refused.status_code, pieces.status_code))

            # 11 An agent given only this base cannot be pointed at the other base.
            model = data(ag.get("/v1/model-aliases"))[0]["name"]
            agent = data(ag.post("/v1/agents", json={"name": run.name("Harbor policy helper"), "role": "Answers staff questions from the travel policy", "model": model}))
            save_collections(ag, agent["id"], kb)
            wider = ag.post("/chat/threads", json={"agentId": agent["id"], "kbIds": [other]})
            check("11 a chat cannot add a base the agent was not given", wider.status_code == 422, wider.text[:200])

        finally:
            # Adding files makes sources the bases keep after they are deleted; a file a source still reads refuses
            # deletion (409), so they are tracked here and go first.
            for source in (data(k.get("/v1/sources", params={"limit": 200})) or {}).get("data", []):
                if source.get("name", "").startswith(run.prefix):
                    run.track(k, f"/v1/sources/{source['id']}")

    finish()


main()
