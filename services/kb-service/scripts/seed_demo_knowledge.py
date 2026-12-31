"""Seeds the banker demo's knowledge: renders the markdown under seed/ into text PDFs (one section per
page, so citations carry a page and a section), creates the two knowledge bases with their owners through kb-service's
API, puts the PDFs in Files (files-service), adds them to their sources by id and syncs, and runs the demo questions
through K12, printing each one's best score against the retrieval floor.

    uv run python scripts/seed_demo_knowledge.py --kb http://127.0.0.1:8740 --files http://127.0.0.1:8750 \
        --platform http://127.0.0.1:8710
    uv run python scripts/seed_demo_knowledge.py ... --agents http://127.0.0.1:8700   # also wires ag_advisor, ag_policy
    uv run python scripts/seed_demo_knowledge.py ... --as <email>                      # who wires them (default James)
    uv run python scripts/seed_demo_knowledge.py ... --agents <url> --tools <url>      # bank module set up first

With --agents the bank module is set up first (tools-service/scripts/reimport_bank_module.py's ensure_bank_module):
ag_advisor's search_customers and the other reads are its operations, and agents-service refuses an agent granted a
tool its team lacks. It runs only when --tools is on this machine, writing the fake bank's dev key, and needs the fake
bank serving api.bank.test with that host and its range on tools-service's egress allow-list. --bank-decide-as approves
its Security review (default Nadia), --secrets-as writes its settings (default Samuel). A refusal stops before any
agent.
    uv run python scripts/seed_demo_knowledge.py ... --fees v2                        # replaces the fee schedule
    uv run python scripts/seed_demo_knowledge.py --kb <url> --token <bearer>           # a harness's own stack

A harness imports `seed_from(kb_url, files_url, token=...)` (or `dev=True`) and gets the bases and the K12 scores back.

Retail products is owned by the builder (James), Branch operations by the operations team's admin (Priya). Both are
the operations team's, as are ag_advisor and ag_policy that answer from them: a turn searches only its own team's
bases. Each base is written by its owner, a builder or admin of that team, which kb-service requires. Rendering alone:
`--render-only`.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Flowable, PageBreak, Paragraph, SimpleDocTemplate

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from own_upload import own_upload_url

SEED = Path(__file__).resolve().parents[1] / "seed"
PDFS = SEED / "pdfs"
JAMES, PRIYA = "j.richardson@harborpine.example", "p.shah@harborpine.example"
# Security's approver, who approves the bank module's review, and its admin, who writes the module's settings.
NADIA, SAMUEL = "n.petrov@harborpine.example", "s.adeyemi@harborpine.example"
SECURITY = "team_security"
TOOLS_SCRIPTS = Path(__file__).resolve().parents[2] / "tools-service" / "scripts"
# The bank step writes the fake bank's dev key, so it runs only against a tools-service on this machine.
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# The operations team's approver, by default: decides the publish requests the wiring files, since a change to what an
# agent may call waits for a reviewer other than the person who asked (--decide-as names another).
MAYA = "m.okafor@harborpine.example"
DOCUMENTS = {
    "retail-product-sheet": "Retail Product Sheet",
    "branch-operations-manual": "Branch Operations Manual",
    "fee-schedule-v1": "Fee Schedule",
    "fee-schedule-v2": "Fee Schedule",
}
# The demo questions, the base each is asked of, and whether the base covers it. The first is a bank question (the
# advisor's tools answer it), so no base covers it either.
QUESTIONS: list[tuple[str, str, bool]] = [
    ("What does Priya Natarajan have with us?", "retail", False),
    ("Compare Savings Plus and Money Market for her", "retail", True),
    # What a banker asks the advisor about the products in the demo: the rate, the minimum balance and the fee.
    ("What is the interest rate on Savings Plus, and how does it compare with Money Market?", "retail", True),
    ("What is the minimum balance to open Money Market?", "retail", True),
    ("What is the monthly fee on Everyday Chequing?", "retail", True),
    ("What is the fee for an outgoing wire transfer?", "branch", True),
    ("What is the daily ATM withdrawal limit?", "branch", True),
    ("How do I place a stop payment on a cheque?", "branch", True),
    ("What is the prepayment penalty on a fixed-rate mortgage?", "branch", False),
]
FLOOR = 0.5
# Puts a PDF in Files as the person `kb` is signed in as and returns its file id: (kb client, file name, bytes).
Store = Callable[[httpx.AsyncClient, str, bytes], Awaitable[str]]


def files_store(files_url: str) -> Store:
    """Files over HTTP, the upload the console makes: a ticket, the bytes, then complete. Sent with the kb client's
    headers, so the file belongs to the team the source is written in."""

    async def store(kb: httpx.AsyncClient, name: str, body: bytes) -> str:
        who = {k: v for k, v in kb.headers.items() if k.lower() in ("authorization", "x-dev-user", "x-team-id")}
        async with httpx.AsyncClient(base_url=files_url, headers=who, timeout=120) as files:
            ticket = data(
                await files.post(
                    "/v1/files/uploads",
                    json={
                        "name": name,
                        "size": len(body),
                        "mime": "application/pdf",
                        "purpose": "knowledge_source",
                        "digest": hashlib.sha256(body).hexdigest(),
                    },
                ),
                201,
            )
            put = await files.put(
                own_upload_url(ticket["uploadUrl"]), headers=ticket.get("headers") or {}, content=body
            )
            if put.status_code >= 300:
                raise SystemExit(f"PUT {name} -> {put.status_code} {put.text[:300]}")
            done = data(await files.post(f"/v1/files/uploads/{ticket['fileId']}/complete"))
            return str(done["file"]["id"])

    return store


def render(markdown: str, title: str) -> bytes:
    """`#` is the document title, each `##` starts a page with its heading, paragraphs are blank-line separated."""
    styles = getSampleStyleSheet()
    story: list[Flowable] = [Paragraph(title, styles["Title"])]
    sections = 0
    for block in markdown.split("\n\n"):
        text = " ".join(line.strip() for line in block.strip().splitlines())
        if not text or text.startswith("# "):
            continue
        if text.startswith("## "):
            if sections:
                story.append(PageBreak())
            sections += 1
            story.append(Paragraph(text[3:], styles["Heading1"]))
        else:
            story.append(Paragraph(text, styles["BodyText"]))
    out = io.BytesIO()
    # invariant: fixed creation date and object ids, so a re-render of unchanged markdown is byte-identical and the
    # committed PDFs do not show as modified after every seed run.
    SimpleDocTemplate(out, pagesize=A4, title=title, invariant=1).build(story)
    return out.getvalue()


def render_all() -> dict[str, Path]:
    PDFS.mkdir(parents=True, exist_ok=True)
    written: dict[str, Path] = {}
    for stem, title in DOCUMENTS.items():
        target = PDFS / f"{stem}.pdf"
        target.write_bytes(render((SEED / f"{stem}.md").read_text(), title))
        written[stem] = target
    return written


def data(r: httpx.Response, status: int | None = None) -> Any:
    body = r.json()
    if (status is not None and r.status_code != status) or not body.get("success"):
        raise SystemExit(f"{r.request.method} {r.request.url.path} -> {r.status_code} {r.text[:300]}")
    return body["data"]


async def save_agent(
    agents: httpx.AsyncClient, agent_id: str, fields: dict[str, Any], headers: dict[str, str]
) -> httpx.Response:
    """Save spec keys on an agent: its spec is read, each key of `fields` replaces its part, and the document goes
    back by PUT naming the copy it read (baseVersion, baseDigest) as the API requires; returns the PUT."""
    path = f"/v1/agents/{agent_id}/spec"
    seen = await agents.get(path, headers=headers)
    view: dict[str, Any] = (seen.json().get("data") or {}) if seen.status_code == 200 else {}
    spec: dict[str, Any] = {**(view.get("spec") or {}), **fields}
    body: dict[str, Any] = {"spec": spec, "baseVersion": view.get("version"), "baseDigest": view.get("digest")}
    return await agents.put(path, json=body, headers=headers)


@dataclass
class Seeded:
    retail_kb: str
    branch_kb: str
    retail_source: str
    branch_source: str
    fee_source: str


async def synced(kb: httpx.AsyncClient, source_id: str) -> dict[str, Any]:
    """Asks for the source's sync and reads its run until it has ended."""
    run = data(await kb.post(f"/v1/sources/{source_id}/sync"))  # 200 once ended, else 202 `queued`
    while run["status"] in ("queued", "running"):
        await asyncio.sleep(0.5)
        run = data(await kb.get(f"/v1/sync-runs/{run['id']}"))
    return run


async def seed_base(
    kb: httpx.AsyncClient,
    store: Store,
    *,
    name: str,
    owner: str,
    collection: str,
    files: dict[str, dict[str, bytes]],
    description: str,
) -> tuple[str, list[str]]:
    """One file source per document set, the base over them, then the uploads and a sync of each source, so the
    base's last refresh is the sync. A base of this name and owner, and a source of each name, are reused, so a
    second run adds nothing (uploads deduplicate, the sync reports unchanged). Returns the base id and the source
    ids, in `files` order."""
    existing = {s["name"]: s for s in data(await kb.get("/v1/sources", params={"pageSize": 100}))["data"]}
    sources: list[dict[str, Any]] = []
    for source_name in files:
        src = existing.get(source_name) or data(
            await kb.post(
                "/v1/sources",
                json={"type": "file", "name": source_name, "collection": collection, "owner": owner},
            ),
            201,
        )
        sources.append(src)
    bases = data(await kb.get("/v1/knowledge-bases", params={"pageSize": 100, "search": name}))["data"]
    base = next((b for b in bases if b["name"] == name and b["owner"] == owner), None) or data(
        await kb.post(
            "/v1/knowledge-bases",
            json={
                "name": name,
                "owner": owner,
                "description": description,
                "sourceIds": [str(s["id"]) for s in sources],
            },
        ),
        201,
    )
    for src, (source_name, pdfs) in zip(sources, files.items(), strict=True):
        ids = [await store(kb, file_name, body) for file_name, body in pdfs.items()]
        data(await kb.post(f"/v1/sources/{src['id']}/files", json={"fileIds": ids}))
        run = await synced(kb, str(src["id"]))
        if run["status"] not in ("success", "unchanged"):
            raise SystemExit(f"sync of {source_name} ended {run['status']}: {run.get('errors')}")
    return str(base["id"]), [str(s["id"]) for s in sources]


async def seed(kb_for: dict[str, httpx.AsyncClient], store: Store, pdfs: dict[str, Path]) -> Seeded:
    """`kb_for` maps each base owner's email to the kb-service client that writes that base: one signed in as a
    builder or admin of the owning team (James and Priya, each for their own base)."""
    retail, retail_sources = await seed_base(
        kb_for[JAMES],
        store,
        name="Retail products",
        owner=JAMES,
        collection="Retail",
        files={"Retail product sheets": {"retail-product-sheet.pdf": pdfs["retail-product-sheet"].read_bytes()}},
        description="Product sheets for the retail accounts advisors sell.",
    )
    branch, branch_sources = await seed_base(
        kb_for[PRIYA],
        store,
        name="Branch operations",
        owner=PRIYA,
        collection="Operations",
        files={
            "Branch operations manual": {"branch-operations-manual.pdf": pdfs["branch-operations-manual"].read_bytes()},
            "Fee schedule": {"fee-schedule.pdf": pdfs["fee-schedule-v1"].read_bytes()},
        },
        description="The branch manual and the fee schedule tellers answer from.",
    )
    return Seeded(retail, branch, retail_sources[0], branch_sources[0], branch_sources[1])


async def replace_fee_schedule(kb: httpx.AsyncClient, store: Store, seeded: Seeded, pdf: bytes) -> dict[str, Any]:
    """Version 2 of the fee schedule under the same file name: the sync replaces v1 and the Changes page shows it."""
    file_id = await store(kb, "fee-schedule.pdf", pdf)
    data(await kb.post(f"/v1/sources/{seeded.fee_source}/files", json={"fileIds": [file_id]}))
    return await synced(kb, seeded.fee_source)


async def ask(kb_for: dict[str, httpx.AsyncClient], seeded: Seeded) -> list[dict[str, Any]]:
    """Every demo question through K12 on its base, asked by the client of the team that owns the base (`kb_for`, as
    seed takes it): another team's base answers 404. The best passage's score (None when nothing passes
    the floor)."""
    out: list[dict[str, Any]] = []
    for question, base, covered in QUESTIONS:
        kb_id, owner = (seeded.retail_kb, JAMES) if base == "retail" else (seeded.branch_kb, PRIYA)
        answer = data(await kb_for[owner].post(f"/v1/knowledge-bases/{kb_id}/query", json={"question": question}))
        chunks: list[dict[str, Any]] = list(answer.get("chunks") or [])
        # A lane's own score is what its threshold reads; the fused score only orders the pieces.
        best = max((max(c["lanes"].values()) for c in chunks if c.get("lanes")), default=None)
        cite = answer["citations"][0] if answer.get("citations") else None
        out.append(
            {
                "question": question,
                "base": base,
                "covered": covered,
                "score": best,
                "cites": f"{cite['title']} p. {cite.get('page')}" if cite else None,
                "ok": (best is not None and best >= FLOOR) if covered else best is None,
            }
        )
    return out


async def wire_agents(
    agents: httpx.AsyncClient, seeded: Seeded, approver: httpx.AsyncClient | None = None, decider: str = MAYA
) -> None:
    """The seeded agents name their bases by id: ag_advisor the Retail products base, ag_policy Branch operations. A
    request the team's publish policy holds for a reviewer is approved by `approver` (signed in as `decider`), so the
    agent's tools are live when the seed ends; without one it stays waiting and the live agent keeps the tools it had,
    which the last line names."""
    # search_customers finds a customer an advisor names without an id ("What does Priya Natarajan have with us?").
    reads = ["search_customers", "get_customer", "list_accounts", "list_transactions"]
    # The seeded agents belong to the operations team (agent_registry.SEED_TEAM); the caller acts in it.
    team = {"X-Team-Id": "team_ops"}
    # The advisor may also start the seeded v2 customer summary workflow, found through search_tools.
    advisor = [*reads, "workflow:customer_summary"]
    waiting: list[str] = []
    for agent_id, kb_ids, tools in (("ag_advisor", [seeded.retail_kb], advisor), ("ag_policy", [seeded.branch_kb], [])):
        body: dict[str, Any] = {"collections": kb_ids, "toolIds": tools}
        r = await save_agent(agents, agent_id, body, team)
        patched = data(r)
        r = await agents.post(
            f"/v1/agents/{agent_id}/publish-requests",
            json={"version": patched["version"], "note": "demo knowledge bases"},
            headers=team,
        )
        review: dict[str, Any] = data(r)
        decided = ""
        if review.get("status") == "pending" and approver is not None:
            done = await approver.post(f"/v1/publish-requests/{review['id']}/decision", json={"decision": "approved"})
            if done.status_code != 200:
                sys.exit(
                    f"{decider} could not approve {review['id']} for {agent_id}: {done.status_code} {done.text[:200]}"
                )
            decided = f", approved by {decider}"
        elif review.get("status") == "pending":
            waiting.append(str(review.get("id")))
        print(f"{agent_id}: collections {kb_ids}, publish request {r.status_code}{decided}")
    if waiting:
        print(f"waiting for a reviewer, the live agents keep the tools they had: {', '.join(waiting)}")


async def bank_module(args: argparse.Namespace, builder: dict[str, str]) -> None:
    """The bank module set up on this machine's tools-service (reimport_bank_module.ensure_bank_module): its settings
    in the builder's team, the module and its Security review approved as `--bank-decide-as`. A deployed stack is set
    up by its own deploy, and a harness token names one person, so both are skipped with the reason. A refused or
    unreachable step stops the seed before any agent is saved."""
    if not args.tools:
        # The use-case stack sets the module up in its own step (reimport_bank_module.py); one owner per run.
        print("bank module: skipped, no --tools given; the caller sets the module up")
        return
    if args.token:
        print("bank module: skipped, --token names one person and the step needs a Security approver and admin")
        return
    tools: str = args.tools
    host = urlparse(tools).hostname or ""
    if host not in LOOPBACK:
        print(f"bank module: skipped, {args.tools} is not on this machine; a deployed stack's deploy sets it up")
        return
    # Imported here so seeding the bases alone never needs tools-service's scripts folder on the path.
    sys.path.insert(0, str(TOOLS_SCRIPTS))
    from reimport_bank_module import (  # noqa: PLC0415
        DEV_BANK_KEY,
        DEV_WEBHOOK_SECRET,
        HOLD_TEAM,
        HOST,
        ensure_bank_module,
    )

    team = builder.get("X-Team-Id", "team_ops")
    if args.dev:
        approver = {"X-Dev-User": args.bank_decide_as, "X-Team-Id": SECURITY}
        keeper = {"X-Dev-User": args.secrets_as, "X-Team-Id": SECURITY}
    else:
        approver = sign_in(args.platform, args.bank_decide_as, args.password) | {"X-Team-Id": SECURITY}
        keeper = sign_in(args.platform, args.secrets_as, args.password) | {"X-Team-Id": SECURITY}
    try:
        async with (
            httpx.AsyncClient(base_url=args.tools, headers=builder, timeout=60) as api,
            httpx.AsyncClient(base_url=args.tools, headers=keeper, timeout=60) as secrets,
            httpx.AsyncClient(base_url=args.agents, headers=approver, timeout=60) as decider,
        ):
            module = await ensure_bank_module(
                api,
                secrets,
                decider,
                host=HOST,
                hold_team=HOLD_TEAM,
                bank_key=DEV_BANK_KEY,
                webhook_secret=os.environ.get("FAKE_BANK_WEBHOOK_SECRET", DEV_WEBHOOK_SECRET),
                team=team,
                report=print,
            )
    except httpx.HTTPError as e:
        sys.exit(f"bank module: {args.tools} or {args.agents} did not answer ({e!r}); no agent was saved")
    except SystemExit as e:
        # Only someone holding Approvals · decide (Admin by default) may approve their own request.
        hint = f"; pass another --bank-decide-as than {args.bank_decide_as}" if "own_request" in str(e.code) else ""
        sys.exit(f"bank module: {e.code}{hint}; no agent was saved")
    print(f"bank module {module['id']}: {len(module['operations'])} operations, version {module['version']}")


def owner_headers(*, token: str | None = None, dev: bool = False) -> dict[str, dict[str, str]]:
    """Headers per owner for a stack that is not signed in through platform-service: one bearer `token` for both
    (the bases then belong to that token's person), or dev's `X-Dev-User` naming each owner."""
    if token:
        return {who: {"Authorization": f"Bearer {token}"} for who in (JAMES, PRIYA)}
    if dev:
        # Each base's team, as kb-service's dev-start seed makes it, so its files go into that team's Files.
        return {
            JAMES: {"X-Dev-User": JAMES, "X-Team-Id": "team_ops"},
            PRIYA: {"X-Dev-User": PRIYA, "X-Team-Id": "team_ops"},
        }
    raise ValueError("owner_headers needs a token or dev=True")


async def seed_from(
    kb_url: str,
    files_url: str,
    *,
    headers: dict[str, dict[str, str]] | None = None,
    token: str | None = None,
    dev: bool = False,
) -> tuple[Seeded, list[dict[str, Any]]]:
    """For a harness: seeds the kb-service at `kb_url` and returns the bases with the K12 scores. `headers` is per
    owner (JAMES, PRIYA); else `token` or `dev` builds them (owner_headers)."""
    pdfs = render_all()
    by_owner = headers or owner_headers(token=token, dev=dev)
    async with (
        httpx.AsyncClient(base_url=kb_url, headers=by_owner[JAMES], timeout=120) as james,
        httpx.AsyncClient(base_url=kb_url, headers=by_owner[PRIYA], timeout=120) as priya,
    ):
        seeded = await seed({JAMES: james, PRIYA: priya}, files_store(files_url), pdfs)
        return seeded, await ask({JAMES: james, PRIYA: priya}, seeded)


def approver_headers(args: argparse.Namespace) -> dict[str, str] | None:
    """Headers of the person who approves what the wiring files, in the operations team. None under one shared
    `--token` (it names a single person), for `--decide-as ""`, and when that person is the one wiring: a person cannot
    decide their own request."""
    if args.token or not args.decide_as or args.decide_as == args.email:
        return None
    if args.dev:
        return {"X-Dev-User": args.decide_as, "X-Team-Id": "team_ops"}
    try:
        return sign_in(args.platform, args.decide_as, args.password) | {"X-Team-Id": "team_ops"}
    except SystemExit as gone:
        # A platform without the demo people has no Maya; the wiring then waits for whoever reviews there.
        print(f"no approver for the wiring publishes: {gone}")
        return None


def sign_in(platform: str, email: str, password: str) -> dict[str, str]:
    r = httpx.post(f"{platform}/v1/auth/sign-in", json={"email": email, "password": password}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"sign-in as {email} failed: {r.status_code} {r.text[:200]}")
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kb", default=f"http://127.0.0.1:{os.environ.get('OPS_KB_PORT', '8740')}")
    ap.add_argument("--files", default=f"http://127.0.0.1:{os.environ.get('OPS_FILES_PORT', '8750')}")
    ap.add_argument("--platform", default=f"http://127.0.0.1:{os.environ.get('OPS_PLATFORM_PORT', '8710')}")
    ap.add_argument("--agents", help="agents-service base URL; set to wire ag_advisor and ag_policy to the bases")
    ap.add_argument("--as", dest="email", default=JAMES, help="who wires the agents (platform sign-in); default James")
    ap.add_argument(
        "--tools",
        help="tools-service base URL; with --agents the bank module is set up there first (on this machine only); "
        "left out, the step is skipped",
    )
    ap.add_argument(
        "--bank-decide-as", default=NADIA, help="the Security approver who approves the bank module's review"
    )
    ap.add_argument("--secrets-as", default=SAMUEL, help="the Security admin who writes the bank module's settings")
    ap.add_argument(
        "--decide-as",
        default=MAYA,
        help="who approves the wiring's publish requests (default Maya); empty leaves them waiting",
    )
    ap.add_argument("--dev", action="store_true", help="dev auth: X-Dev-User headers instead of platform sign-in")
    ap.add_argument("--token", help="one platform token for both owners (a harness's), instead of signing in")
    ap.add_argument("--password", default=os.environ.get("OPS_PLATFORM_DEMO_PASSWORD", "northfield-demo"))
    ap.add_argument("--fees", choices=["v1", "v2"], default="v1", help="v2 replaces the fee schedule after seeding")
    ap.add_argument("--render-only", action="store_true")
    args = ap.parse_args()

    pdfs = render_all()
    print("rendered " + ", ".join(p.name for p in pdfs.values()))
    if args.render_only:
        return
    if args.token or args.dev:
        headers = owner_headers(token=args.token, dev=args.dev)
    else:
        # Each base's team, as the dev path names it: a seeded person belongs to every team, so kb-service asks which.
        writers = {JAMES: (JAMES, "team_ops"), PRIYA: (PRIYA, "team_ops")}
        headers = {
            owner: sign_in(args.platform, who, args.password) | {"X-Team-Id": team}
            for owner, (who, team) in writers.items()
        }
    asyncio.run(run(args, headers, pdfs))


async def run(args: argparse.Namespace, headers: dict[str, dict[str, str]], pdfs: dict[str, Path]) -> None:
    async with (
        httpx.AsyncClient(base_url=args.kb, headers=headers[JAMES], timeout=120) as james,
        httpx.AsyncClient(base_url=args.kb, headers=headers[PRIYA], timeout=120) as priya,
    ):
        store = files_store(args.files)
        seeded = await seed({JAMES: james, PRIYA: priya}, store, pdfs)
        print(
            f"Retail products {seeded.retail_kb} (owner {JAMES}); Branch operations {seeded.branch_kb} (owner {PRIYA})"
        )
        if args.fees == "v2":
            synced = await replace_fee_schedule(priya, store, seeded, pdfs["fee-schedule-v2"].read_bytes())
            print(f"fee schedule v2: sync {synced['status']} {synced['counts']}")
        for row in await ask({JAMES: james, PRIYA: priya}, seeded):
            mark = "ok" if row["ok"] else "BELOW FLOOR" if row["covered"] else "UNEXPECTED PASSAGE"
            print(f"  {mark:>18}  score={row['score']}  cites={row['cites']}  {row['question']}")
        if args.agents:
            who = headers.get(args.email) or (
                {"X-Dev-User": args.email} if args.dev else sign_in(args.platform, args.email, args.password)
            )
            # The advisor's search_customers and the other reads are the bank module's: without it agents-service
            # refuses the save with 422 "search_customers is not a tool this team may use".
            await bank_module(args, who)
            second = approver_headers(args)
            async with httpx.AsyncClient(base_url=args.agents, headers=who, timeout=60) as agents:
                if second is None:
                    await wire_agents(agents, seeded)
                else:
                    async with httpx.AsyncClient(base_url=args.agents, headers=second, timeout=60) as approver:
                        await wire_agents(agents, seeded, approver, args.decide_as)


if __name__ == "__main__":
    main()
