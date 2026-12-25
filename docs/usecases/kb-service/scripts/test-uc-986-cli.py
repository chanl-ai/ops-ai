# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-986 a builder deletes one document from a knowledge base, cli layer: docs/usecases/kb-service/delete-one-document-
from-a-knowledge.md, stories S5 to S7 (steps 6-13). A builder holds two payment pages in a push source, deletes one with
`opsai kb delete-document`, and the base no longer finds it; the plain `opsai kb search` view prints each passage's piece
number and place, and `--keyword-floor`, `--collection` and `--filter` each narrow a search. Own kb-service with its
files-service and documents-service, reading the address from a saved profile; no model is called."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from usecase_harness import ROOT, check, finish, kb

WIRE = {
    "name": "fees/wire-fees",
    "title": "Wire fees",
    "text": "## Fees\n\nAn outgoing domestic wire costs 25 dollars.",
}
CARD = {
    "name": "limits/card-limits",
    "title": "Card limits",
    "text": "## Limits\n\nA debit card withdraws 500 dollars a day.",
}


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="uc-986-cli-") as tmp, kb(Path(tmp) / "files") as k:
        config = Path(tmp) / "ops-config.json"
        kb_url = str(k.base_url).rstrip("/")
        profile = {"baseUrl": "http://127.0.0.1", "team": "team_ops", "anonymous": True, "services": {"kb": kb_url}}
        config.write_text(json.dumps({"profiles": {"local": profile}, "current": "local"}))
        env = {**os.environ, "OPS_CONFIG": str(config)}
        env.pop("VIRTUAL_ENV", None)

        def opsai(*args: str, as_json: bool = True) -> tuple[int, Any, str]:
            """The exit status, what was printed (parsed when it is JSON) and what went to stderr."""
            argv = ["uv", "run", "--quiet", "--project", str(ROOT / "sdk" / "python"), "opsai", "kb", *args]
            ran = subprocess.run(
                [*argv, "--json"] if as_json else argv,
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=300,
            )
            body: Any = ran.stdout.strip()
            if as_json:
                body = json.loads(body) if ran.returncode == 0 and body else {"error": ran.stderr[-400:]}
            return ran.returncode, body, ran.stderr.strip()

        def stderr_tail(err: str) -> str:
            return " / ".join(err.splitlines()[-2:])

        def passages(base: str, question: str) -> list[dict[str, Any]]:
            code, body, _ = opsai("search", base, question)
            return list(body.get("passages", [])) if code == 0 and isinstance(body, dict) else []

        def documents(base: str) -> dict[str, str]:
            """Each document's title with the id `opsai kb documents` lists for it."""
            code, rows, _ = opsai("documents", base)
            return {r["title"]: r["id"] for r in rows} if code == 0 and isinstance(rows, list) else {}

        _, base, _ = opsai("create", "Payment pages", "--owner", "maya@harborpine.example")
        _, src, _ = opsai("add-source", "Payment pages feed", "--kb", str(base.get("id")))
        pushed = []
        for page in (WIRE, CARD):
            _, reply, _ = opsai(
                "push", str(src.get("id")), "--name", page["name"], "--title", page["title"], "--text", page["text"]
            )
            pushed.append(reply)
        kb_id = str(base.get("id"))
        check(
            "6 opsai kb makes a base and a push source and pushes two documents",
            bool(base.get("id") and src.get("id")) and [p.get("outcome") for p in pushed] == ["created", "created"],
            {"base": base, "source": src, "pushed": pushed},
        )

        listed = documents(kb_id)
        wire_id = listed.get("Wire fees", "")
        check(
            "7 opsai kb documents lists both, with the id the push gave, and search finds Wire fees",
            set(listed) == {"Wire fees", "Card limits"}
            and wire_id == (pushed[0].get("item") or {}).get("id")
            and any("domestic wire" in p.get("text", "") for p in passages(kb_id, "domestic wire costs")),
            {"documents": listed, "pushed": [(p.get("item") or {}).get("id") for p in pushed]},
        )

        # No --json: what the verb prints is the fix's to choose; only its exit status and the effect are the use case's.
        code, out, err = opsai("delete-document", wire_id, as_json=False)
        check(
            "8 opsai kb delete-document removes the document by its id",
            code == 0,
            {"exit": code, "stdout": out[-200:], "stderr": stderr_tail(err)},
        )

        left = passages(kb_id, "domestic wire costs")
        after = documents(kb_id)
        found = [(p.get("title"), p.get("text", "")) for p in left]
        check(
            "9 search no longer returns the deleted document, documents lists only the other one",
            code == 0
            and not any("domestic wire" in text or title == "Wire fees" for title, text in found)
            and any(p.get("title") == "Card limits" for p in passages(kb_id, "debit card withdraws"))
            and set(after) == {"Card limits"},
            {"passages": found, "documents": after},
        )

        code2, out2, err2 = opsai("delete-document", wire_id, as_json=False)
        check(
            "10 deleting the same id again exits non-zero with the service's answer, not a usage error",
            code == 0 and code2 != 0 and "usage:" not in err2,
            {"first": code, "again": code2, "stdout": out2[-200:], "stderr": stderr_tail(err2)},
        )

        # The same search as --json and as the plain view: the plain lines must carry each passage's piece number and
        # place, as "#<number> <place>", so a reader of the terminal can open the piece the pieces tab shows.
        found_json = passages(kb_id, "debit card withdraws")
        code3, plain, err3 = opsai("search", kb_id, "debit card withdraws", as_json=False)
        wants = [f"#{p.get('pieceNumber')} {p.get('location')}" for p in found_json]
        check(
            "11 the plain search view prints #<piece number> <place> for each passage --json lists",
            code3 == 0
            and bool(found_json)
            and all((p.get("pieceNumber") or 0) >= 1 and p.get("location") for p in found_json)
            and all(want in plain for want in wants),
            {"wants": wants, "plain": plain[-400:], "stderr": stderr_tail(err3)},
        )

        # Narrowing, one option at a time against the same question, so each check can fail on its own option. The
        # question shares two of its three words with Card limits: found at the base's floor, not at a higher one.
        question = "debit card overdraft"
        wide = passages(kb_id, question)
        _, floored, _ = opsai("search", kb_id, question, "--keyword-floor", "0.9")
        _, elsewhere, _ = opsai("search", kb_id, question, "--collection", "mortgages")
        _, unmet, _ = opsai("search", kb_id, question, "--filter", "region=north")
        check(
            "12 a higher keyword floor, another collection and a filter no document meets each return no passage",
            any(p.get("title") == "Card limits" for p in wide)
            and all(isinstance(r, dict) and r.get("passages") == [] for r in (floored, elsewhere, unmet)),
            {"wide": [p.get("title") for p in wide], "floored": floored, "elsewhere": elsewhere, "unmet": unmet},
        )

        code4, _, err4 = opsai("search", kb_id, question, "--filter", "region")
        check(
            "13 a filter with no value is refused by the command, naming it",
            code4 != 0 and "region" in err4 and "name=value" in err4,
            {"exit": code4, "stderr": stderr_tail(err4)},
        )
    finish()


main()
