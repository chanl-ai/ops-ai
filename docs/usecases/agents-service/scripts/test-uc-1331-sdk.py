# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-1331, sdk layer: docs/usecases/agents-service/an-agent-reads-a-long-paper.md.

James attaches a paper of 60,000 characters to a chat with his team's assistant, through the Python SDK. The scripted
model calls the tools the message names, so the use case reads on as an agent does: from where each answer stopped,
until nothing is left. Own services, each checking platform-service's sign-in: files-service, documents-service, the
tool gateway and agents-service."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
from steps import required
from usecase_harness import (
    AGENTS_PORT,
    PLATFORM_INTERNAL_PORT,
    PLATFORM_PORT,
    ROOT,
    agents,
    bearer,
    check,
    documents,
    files,
    finish,
    platform,
    put_in_files,
    signed_in,
    tools,
)

sys.path.insert(0, str(ROOT / "sdk" / "python" / "src"))
from ops_ai import OpsAI
from ops_ai.errors import NotFound

AUTH = {
    "OPS_AUTH_MODE": "platform",
    "OPS_PLATFORM_URL": f"http://127.0.0.1:{PLATFORM_PORT}",
    "OPS_PLATFORM_INTERNAL_PORT": str(PLATFORM_INTERNAL_PORT),
}
# No agent here holds a knowledge base, so nothing answers at this address.
NO_KNOWLEDGE = "http://127.0.0.1:9"
FACT = "The committee sets the settlement date to 14 March 2031."
LINE = "The committee heard the report of the working group and took note of it. "
# Sixty pages of 1,000 characters; the fact is the last line of the last page.
PAGES = [(f"Page {n}. " + LINE * 20)[:999] + "\n" for n in range(1, 61)]
PAPER = "".join(PAGES)[: 60_000 - len(FACT) - 1] + "\n" + FACT


def address(service: httpx.Client) -> str:
    return str(service.base_url).rstrip("/")


def main() -> None:
    with (
        tempfile.TemporaryDirectory(prefix="uc1331-") as tmp,
        platform() as (people, _),
        files(Path(tmp) / "files", scanning="off") as stored_files,
        documents(address(stored_files), env=AUTH) as readings,
        tools(readers := AUTH | {"OPS_FILES_URL": address(stored_files), "OPS_DOCUMENTS_URL": address(readings)}) as gw,
        agents(gateway_url=address(gw), kb_url=NO_KNOWLEDGE, env=readers),
    ):
        james: Any = OpsAI.sign_in(
            "j.richardson@harborpine.example",
            "northfield-demo",
            team="team_ops",
            base_url="http://127.0.0.1",
            services={
                "platform": f"http://127.0.0.1:{PLATFORM_PORT}",
                "agents": f"http://127.0.0.1:{AGENTS_PORT}",
                "files": address(stored_files),
            },
        )
        stored = james.upload("minutes.txt", PAPER.encode(), mime="text/plain", purpose="chat_attachment")
        paper: dict[str, Any] = {
            "fileId": str((stored.get("file") or stored)["id"]),
            "name": "minutes.txt",
            "size": len(PAPER),
        }
        chat = str(james.chat.start()["id"])

        def say(text: str, *attachments: dict[str, Any]) -> dict[str, Any]:
            """Sends a message, with files when given, and answers the reply as the conversation keeps it."""
            message = {"content": text, **({"attachments": [*attachments]} if attachments else {})}
            list(james.raw.agents.threads_stream_run(chat, {"message": message}))
            return james.chat.get(chat)["messages"][-1]

        def answer(reply: dict[str, Any], tool: str) -> dict[str, Any]:
            called = [c for c in reply.get("toolCalls") or [] if c.get("name") == tool]
            return dict(called[-1].get("output") or {}) if called else {}

        first = say("Here are the minutes.", paper)
        check(
            "1 a paper of 60,000 characters is attached, and the reply says that only part of it was read",
            len(PAPER) == 60_000 and "Only part of minutes.txt was read" in json.dumps(first),
            first,
        )
        listed = answer(say("call list_chat_files {}"), "list_chat_files")
        check(
            "2 the assistant lists the chat's file with its name, kind and length",
            [(f.get("fileId"), f.get("name"), f.get("type"), f.get("characters")) for f in listed.get("files") or []]
            == [(paper["fileId"], "minutes.txt", "text/plain", len(PAPER))],
            listed,
        )
        parts: list[dict[str, Any]] = []
        at: int | None = 0
        while at is not None and len(parts) < 6:
            part = answer(say(f"call read_file {json.dumps({'file': paper['fileId'], 'start': at})}"), "read_file")
            parts.append(part)
            at = part.get("end") if part.get("left") else None
        # The reader gives a line break as a space.
        read = "".join(str(p.get("text")) for p in parts)
        check(
            "3 reading on from where each answer stopped reaches the last page, and the fact on it",
            len(parts) == 3
            and FACT in str(parts[-1].get("text"))
            and FACT not in str(parts[0].get("text"))
            and read == PAPER.replace("\n", " "),
            [p | {"text": f"{len(str(p.get('text')))} characters, ending {str(p.get('text'))[-60:]!r}"} for p in parts],
        )
        past = answer(say(f"call read_file {json.dumps({'file': paper['fileId'], 'start': 70_000})}"), "read_file")
        check(
            "4 a start past the end gives no text and says where the paper ends",
            not past.get("text") and "59999" in json.dumps(past),
            past,
        )

        # A file of another team, attached by its id by somebody who learned it.
        owner = bearer(signed_in(people, "w.kamau@harborpine.example"))
        made = {"name": "Branch closures", "admin": "p.shah@harborpine.example"}
        other = str(required(people.post("/v1/settings/teams", json=made, headers=owner), "/v1/settings/teams")["id"])
        priya = bearer(signed_in(people, "p.shah@harborpine.example"), other)
        body = b"Closures only: the branch closes in May."
        theirs = put_in_files(
            address(stored_files), "closures.txt", body, mime="text/plain", headers=priya, purpose="chat_attachment"
        )
        try:
            say("And this one.", {"fileId": theirs, "name": "closures.txt", "size": len(body)})
            told = "sent"
        except NotFound as e:
            told = str(e)
        after = answer(say("call list_chat_files {}"), "list_chat_files")
        refused = answer(say(f"call read_file {json.dumps({'file': theirs})}"), "read_file")
        check(
            "5 another team's file cannot be attached, is not in the list, and its id gives no text",
            "not found" in told and after == listed and bool(refused.get("error")) and not refused.get("text"),
            {"told": told, "listed": after, "refused": refused},
        )
    finish()


if __name__ == "__main__":
    main()
