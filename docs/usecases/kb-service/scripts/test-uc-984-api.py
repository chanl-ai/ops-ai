"""uc-984, api layer: docs/usecases/kb-service/staff-ask-a-knowledge-base-about.md. Runs on staging or a local stack, as
its role accounts in their one team, with the real model and real reading; it makes a base, files and an agent under the
run's own name and `scratch()` deletes them at the end, also when a step fails. Each check is what the person sees, not a
status code: the fact in the answer, the page in the citation, the reason in plain words."""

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


QUALITY_REASON = "answer quality needs a real model; staging answers on scripted models, so it runs in the documents real-model set"


def skip(name: str, reason: str = QUALITY_REASON) -> None:
    """A step this install cannot judge: printed, never counted as a pass or a fail."""
    print(f"SKIP {name}: {reason}", flush=True)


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
            check("1 the policy PDF is listed by its file name, not '(anonymous)' [known: titles, #434]", policy.get("title") not in ("", "(anonymous)", None), policy.get("title"))

            # 2 A rate in a table on page 4: what the answer says is judged only with a real model.
            skip("2 the table question is answered with $52 and cites page 4")

            # 3 A rule on page 30, asked in a person's own words rather than the policy's. On scripted models this proves the
            # meaning lane ran and returned passages; which passage ranks first and what the answer says need a real model.
            # The scripted embeddings match on shared words, so this wording (step 8's) is the one that reaches the page-30 piece;
            # the everyday hotel wording relies on synonyms and is judged by 3b with a real model.
            hotel = ask(k, kb, "What is the conference lodging cap outside the United States?")
            lanes = hotel.get("lanes")
            check("3 the meaning search ran and returned passages", "meaning" in str(lanes) and bool(hotel.get("passages")), {"lanes": lanes, "passages": len(hotel.get("passages") or [])})
            skip("3b asked as \"What is the nightly hotel limit for a conference in Europe?\", page 30 ranks first and the answer says 265 euros")

            # 4 and 5 One FAQ answer and a scanned page's closing time: both are what the answer says.
            skip("4 the FAQ answer gives the number to call, 1-800-555-0173")
            skip("5 the scanned notice answers 4:30 PM and cites page 1")

            # 6 and 7 A file that cannot be read says why, in words that tell the person what to do.
            locked = rows.get("salary-bands-locked.pdf", {})
            check("6 a password-protected PDF says it is protected by a password [known: K18-K20]", locked.get("status") == "failed" and "password" in str(locked.get("error", "")).lower(), locked.get("error"))
            blank = rows.get("blank-scan.pdf", {})
            reason = str(blank.get("error", ""))
            check("7 a blank scan's reason is plain words with no internal code [known: K18-K20]", blank.get("status") == "failed" and reason != "" and "_" not in reason.split(":", maxsplit=1)[0], reason)

            # 8 A new version of the policy changes the answer: what the answer says needs a real model.
            skip("8 after the new version the answer says 290 euros and cites v2")

            # 9 A chat user may not view knowledge: search is refused, so reading the same text another way is refused too.
            # Known P3 inconsistency, not a leak: the chunks route answers for the same team where search says 403.
            refused = cu.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": "lodging cap"})
            pieces = cu.get(f"/v1/items/{policy.get('id')}/chunks")
            check("9 a chat user, refused search, cannot read the policy's text either [known P3 inconsistency, same team, not a leak]", refused.status_code == 403 and pieces.status_code == 403, (refused.status_code, pieces.status_code))

            # 10 and 11 An agent given only this base answers from it with the fact, and never from the other base.
            model = data(ag.get("/v1/model-aliases"))[0]["name"]
            agent = data(ag.post("/v1/agents", json={"name": "Harbor policy helper", "role": "Answers staff questions from the travel policy", "model": model}))
            save_collections(ag, agent["id"], kb)
            skip("10 the agent's reply states $52 and cites page 4")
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
