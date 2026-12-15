"""Proves that on a fresh stack (database wiped, then `make up`) mail sent to each seeded mailbox starts a workflow run.

    uv run python scripts/fresh_stack_mailboxes.py [--worker-log PATH]

Sends one mail to every mailbox in services/agents-service/seed/mailboxes.json through the stack's own GreenMail, then
waits one poll period plus 10 seconds for a new run started by each address, with no console step and no worker restart
in between. The worker's log must hold no `mailbox_refused` line: a refused mailbox (no secret, or a mail host not
on the egress list) is kept aside until its record changes, so a log with one means the worker started before its
seeds. One PASS or FAIL line per check; the exit status is the number of FAIL lines. Use the stack's ports
(OPS_PORT_OFFSET); never run it against a stack whose GreenMail another stack also reads.
"""

from __future__ import annotations

import argparse
import json
import os
import smtplib
import sys
import time
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "services" / "agents-service" / "seed" / "mailboxes.json"
PLATFORM = f"http://127.0.0.1:{os.environ.get('OPS_PLATFORM_PORT', '8710')}"
AGENTS = f"http://127.0.0.1:{os.environ.get('OPS_AGENTS_PORT', '8700')}"
SMTP = int(os.environ.get("OPS_GREENMAIL_SMTP_PORT", "3025"))
# The worker's poll period (scripts/stack.sh sets OPS_EMAIL_POLL_SECONDS=3) plus the allowed 10 seconds.
WAIT_SECONDS = 3 + 10


def trigger_mailboxes() -> set[str]:
    """The mailboxes the seeded workflows' Email received triggers name: only mail to these can start a run."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            mailbox = (node.get("parameters") or {}).get("mailbox") if node.get("type") == "ops.trigger.email" else None
            if isinstance(mailbox, str) and "@" in mailbox:
                found.add(mailbox)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    files = [
        ROOT / "services/agents-service/seed/engine_workflows.json",
        *sorted((ROOT / "scripts/sample-team").glob("**/*.json")),
    ]
    for path in files:
        walk(json.loads(path.read_text()))
    return found


def headers() -> dict[str, str]:
    r = httpx.post(
        f"{PLATFORM}/v1/auth/sign-in",
        json={"email": "j.richardson@harborpine.example", "password": "northfield-demo"},
        timeout=30,
    )
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['data']['token']}", "X-Team-Id": "team_ops"}


def started_runs(client: httpx.Client) -> dict[str, set[str]]:
    """Run ids by the mailbox address that started them."""
    rows: list[dict[str, Any]] = client.get("/v1/runs", params={"pageSize": 100}).json()["data"]["data"]
    out: dict[str, set[str]] = {}
    for row in rows:
        starter = row.get("startedBy") or {}
        if starter.get("kind") == "trigger":
            out.setdefault(str(starter["id"]), set()).add(str(row["id"]))
    return out


def send(address: str, tag: str) -> None:
    m = EmailMessage()
    m["From"] = "registry@court.example"
    m["To"] = address
    m["Subject"] = f"Fresh stack proof {tag} for {address}"
    m["Message-ID"] = f"<fresh-{tag}-{address}>"
    m.set_content("Please hold the amounts named in this notice.")
    # The levy and intake workflows start only on mail with an attachment (the trigger's hasAttachment).
    m.add_attachment(b"%PDF-1.4 fresh stack proof", maintype="application", subtype="pdf", filename="notice.pdf")
    with smtplib.SMTP("127.0.0.1", SMTP) as s:
        s.send_message(m)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker-log", default=os.environ.get("OPS_LOG_DIR", ".logs") + "/worker.log")
    args = parser.parse_args()
    listened = trigger_mailboxes()
    seeded = [str(m["address"]) for m in json.loads(SEED.read_text())]
    addresses = [a for a in seeded if a in listened]
    for address in seeded:
        if address not in listened:
            print(f"SKIP {address}: no seeded workflow listens to it, so mail to it starts nothing")
    failed = 0
    with httpx.Client(base_url=AGENTS, headers=headers(), timeout=30) as client:
        before = started_runs(client)
        tag = uuid.uuid4().hex[:8]
        for address in addresses:
            send(address, tag)
        sent_at = time.monotonic()
        pending, found = set(addresses), {}
        while pending and time.monotonic() - sent_at < WAIT_SECONDS:
            time.sleep(1)
            now = started_runs(client)
            for address in sorted(pending):
                new = now.get(address, set()) - before.get(address, set())
                if new:
                    found[address] = (sorted(new)[0], time.monotonic() - sent_at)
                    pending.discard(address)
    for address in addresses:
        if address in found:
            run, seconds = found[address]
            print(f"PASS {address} started {run} after {seconds:.1f}s")
        else:
            failed += 1
            print(f"FAIL {address} started no run within {WAIT_SECONDS}s")
    log = Path(args.worker_log)
    if not log.is_file():
        failed += 1
        print(f"FAIL no worker log at {log}")
    else:
        refused = [line for line in log.read_text(errors="replace").splitlines() if "mailbox_refused" in line]
        if refused:
            failed += 1
            print(f"FAIL the worker refused a mailbox ({len(refused)} lines), first: {refused[0][:200]}")
        else:
            print(f"PASS {log} has no mailbox_refused line")
    return failed


if __name__ == "__main__":
    sys.exit(main())
