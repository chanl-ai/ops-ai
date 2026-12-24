# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-kb-5 work a knowledge base's unanswered questions, api layer:
docs/usecases/kb-service/work-a-bases-unanswered-questions.md, steps 1 and 3 to 5. Step 2 (a thumbs down in chat) needs
an agent's chat and is not scripted here. The knowledge service on the target; keyword search, so no model is called."""

from __future__ import annotations

from typing import Any

from usecase_harness import check, client, data, finish, person, scratch

MISS = "Can I pay a mortgage in bitcoin?"
WITH_EMAIL = "Is kim.lee@example.com cleared for a bitcoin mortgage?"
PAGE = {"name": "wire-fees", "title": "Wire fees", "text": "## Fees\n\nAn outgoing domestic wire costs 25 dollars."}


def main() -> None:
    with scratch() as run, client("kb", "admin", run) as k, client("kb", "viewer") as viewer:
        base = data(k.post("/v1/knowledge-bases", json={"name": run.name("payments"), "owner": person("admin")}))
        src = data(
            k.post("/v1/sources", json={"type": "text", "name": run.name("payment-pages"), "kbIds": [base["id"]]})
        )
        data(k.post(f"/v1/sources/{src['id']}/items", json=PAGE))
        data(k.patch(f"/v1/knowledge-bases/{base['id']}", json={"retrieval": {"searchMode": "keyword"}}))
        listed = f"/v1/knowledge-bases/{base['id']}/unanswered"

        def ask(question: str) -> list[Any]:
            body = {"kbIds": [base["id"]], "question": question}
            return (data(k.post("/v1/knowledge-bases/search", json=body)) or {}).get("passages", [])

        def questions(api: Any = None, **params: str) -> list[dict[str, Any]]:
            return data((api or k).get(listed, params=params))["data"]

        answers = [ask(MISS), ask(MISS)]
        opened = questions(status="open")
        check(
            "1 a question the base cannot answer, asked twice, is one open question asked twice with no asker",
            answers == [[], []]
            and [(q["question"], q["count"], q["kind"]) for q in opened] == [(MISS, 2, "unanswered")]
            and person("admin") not in str(opened),
            opened,
        )
        first = opened[0]["id"] if opened else ""
        refused = viewer.patch(f"/v1/knowledge-unanswered/{first}", json={"status": "discarded"}).status_code
        theirs = [q["id"] for q in questions(viewer, status="open")]
        check(
            "5 a viewer lists the question and cannot dismiss it",
            theirs == [first] and refused == 403 and [q["id"] for q in questions(status="open")] == [first],
            {"viewer": theirs, "refused": refused},
        )
        data(k.patch(f"/v1/knowledge-unanswered/{first}", json={"assignee": person("admin")}))
        data(k.patch(f"/v1/knowledge-unanswered/{first}", json={"status": "solved"}))
        solved = questions(status="solved")
        check(
            "3 assigned and marked solved, it leaves Open and is listed under Solved",
            not questions(status="open") and [(q["id"], q["assignee"]) for q in solved] == [(first, person("admin"))],
            {"open": questions(status="open"), "solved": solved},
        )
        ask(WITH_EMAIL)
        masked = questions(status="open")
        check(
            "4 an email address in a question is listed as [email]",
            len(masked) == 1 and "[email]" in masked[0]["question"] and "kim.lee" not in str(masked),
            masked,
        )
    finish()


if __name__ == "__main__":
    main()
