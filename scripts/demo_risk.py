"""Sets the local stack up for the AI Risk demo (`make demo-risk`), from a fresh stack or again.

As Priya Shah, the dev seed's Operations admin, through the public routes only: the team's business lines, the Team
corpus with four policy pages, and three projects from three industries, each with two documents of its own. Each step
is a no-op when already done, so a second run changes nothing. All names and organisations are fictional.

The make target starts the stack with the Risk area on and saved projects (`OPS_FLAGS=risk_area OPS_RISK_SOURCE=stored`)
and points the knowledge answers' alias at a real model first; this script refuses a stack that still serves the sample
portfolio, and a model that writes no answer, rather than demo on the fake.

DEMO_ENV=staging (`make demo-risk ENV=staging`) runs the same steps against the staging app in
~/.config/ops-ai/staging.env, as the roles team's admin in staging-roles.env, acting in that team. It starts nothing and
changes no model alias. It prints the origin, the account and the team, and writes only when CONFIRM names that same
account's email, so the first run is a dry run that waits for a yes.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import httpx

STAGING = os.environ.get("DEMO_ENV") == "staging"
CONF = Path(os.environ.get("OPS_STAGING_CONFIG") or Path.home() / ".config" / "ops-ai")


def read_env(path: Path) -> dict[str, str]:
    """KEY=value lines; values stay in memory and are never printed, except the account's email."""
    if not path.exists():
        sys.exit(f"FAIL  {path} not found; make env-pull fetches it")
    pairs = (re.match(r"^\s*([A-Z0-9_]+)\s*=\s*(.*)$", line) for line in path.read_text().splitlines())
    return {m[1]: m[2].strip().strip('"').strip("'") for m in pairs if m}


if STAGING:
    _app, _roles = read_env(CONF / "staging.env"), read_env(CONF / "staging-roles.env")
    ORIGIN = f"https://{_app['STG_APP']}.fly.dev"
    PLATFORM, KB, CONSOLE = f"{ORIGIN}/api/platform", f"{ORIGIN}/api/kb", ORIGIN
    LEAD, PASSWORD = _roles["STG_ROLE_ADMIN_EMAIL"], _roles["STG_ROLE_ADMIN_PASSWORD"]
    TEAM: str | None = _roles["STG_ROLES_TEAM"]
else:
    PLATFORM = f"http://127.0.0.1:{os.environ.get('OPS_PLATFORM_PORT') or 8710}"
    KB = f"http://127.0.0.1:{os.environ.get('OPS_KB_PORT') or 8740}"
    CONSOLE = f"http://localhost:{os.environ.get('OPS_CONSOLE_PORT') or 3016}"
    LEAD, PASSWORD, TEAM = "p.shah@harborpine.example", "northfield-demo", None
# 20 lower-case letters or digits, kept across runs, so a second run finds the corpus the first one made.
CORPUS_REQUEST = "demoriskcorpus000001"

LINES = ["Retail lending", "Insurance", "Health services"]

POLICIES = [
    (
        "Vendor model change policy",
        "## Vendor model changes\nWhen a vendor changes the model behind a feature we use, the business owner must "
        "notify Model Risk within 10 business days. Model Risk re-runs the validation tests before the change goes "
        "live, and a change that alters a customer outcome needs sign-off from the Second Line.",
    ),
    (
        "Third-party AI due diligence standard",
        "## Due diligence before contract\nEvery vendor that supplies an AI model completes the third-party AI "
        "questionnaire before the contract is signed. The questionnaire covers training data sources, the vendor's own "
        "testing, incident reporting within 72 hours, and the right to audit. Procurement holds the signed copy.",
    ),
    (
        "Human review of automated decisions",
        "## When a person must review\nA decision that declines credit, denies a claim, or changes a patient's care "
        "plan is reviewed by a qualified person before the customer is told. The reviewer records the reason in the "
        "case. Automated approvals do not need review, but a sample of 2 percent is checked each month.",
    ),
    (
        "AI data retention standard",
        "## Keeping prompts and outputs\nPrompts and model outputs that contain customer data are kept for 90 days for "
        "investigation, then deleted. Data used to train or tune a model is listed in the model inventory with its "
        "source and consent basis. Health data is never sent to a vendor model without a signed data agreement.",
    ),
]

PROJECTS = [
    {
        "id": "rp_demo_card_limits",
        "name": "Card credit limit model",
        "kind": "model",
        "businessLine": "Retail lending",
        "usesAi": True,
        "docs": [
            (
                "Card credit limit model overview",
                "## What it does\nThe card credit limit model sets the starting limit for new retail card customers. "
                "It is supplied by Northwind Scoring, a fictional vendor, and runs inside the lending platform. The "
                "business owner is Dana Ortiz, Head of Retail Credit.",
            ),
            (
                "Northwind Scoring change notice",
                "## Notice of model update\nNorthwind Scoring will move the limit model to version 4 next quarter. "
                "Version 4 adds rental payment history as an input. Northwind sent this notice to Retail Credit on the "
                "first business day of the month.",
            ),
        ],
    },
    {
        "id": "rp_demo_claims_triage",
        "name": "Claims triage assistant",
        "kind": "vendor_feature",
        "businessLine": "Insurance",
        "usesAi": True,
        "docs": [
            (
                "Claims triage assistant scope",
                "## Scope\nThe claims triage assistant reads new home insurance claims, suggests a priority and drafts "
                "the first reply to the policyholder. A claims handler approves every reply. It may suggest that a "
                "claim be declined but never declines one itself. The owner is Marcus Lee, Claims Operations.",
            ),
            (
                "Claims triage pilot results",
                "## Pilot\nIn the eight-week pilot the assistant triaged 1,240 claims. Handlers changed the suggested "
                "priority on 6 percent of them. Two drafted replies quoted the wrong excess and were corrected before "
                "sending.",
            ),
        ],
    },
    {
        "id": "rp_demo_refill_reminders",
        "name": "Pharmacy refill reminder bot",
        "kind": "outside_system",
        "businessLine": "Health services",
        "usesAi": True,
        "docs": [
            (
                "Refill reminder bot design",
                "## Design\nThe refill reminder bot texts members of the fictional Clearwater Health plan when a "
                "repeat prescription is due, and answers questions about pickup times. It uses a vendor language model "
                "hosted by Lumen Labs. It does not give medical advice and hands any clinical question to a "
                "pharmacist.",
            ),
            (
                "Lumen Labs data agreement status",
                "## Data agreement\nThe data agreement with Lumen Labs is drafted but not yet signed. Until it is "
                "signed, the bot sends only the member's first name and the pickup date to the vendor model.",
            ),
        ],
    },
]

PROBE = "Who must tell Model Risk when a vendor changes its model, and by when?"


def say(status: str, what: str) -> None:
    print(f"  {status:<5} {what}", flush=True)


def data(r: httpx.Response, what: str, ok: tuple[int, ...] = (200, 201)) -> Any:
    if r.status_code not in ok:
        sys.exit(f"FAIL  {what}: {r.request.method} {r.request.url.path} answered {r.status_code}: {r.text[:300]}")
    return r.json().get("data") if r.content else None


def titles(k: httpx.Client, kb_id: str) -> set[str]:
    rows = data(k.get(f"/v1/knowledge-bases/{kb_id}/documents", params={"pageSize": 100}), "documents")
    return {str(r.get("title")) for r in (rows or {}).get("data", [])}


def pages(k: httpx.Client, kb_id: str, docs: list[tuple[str, str]], where: str) -> None:
    held = titles(k, kb_id)
    for title, text in docs:
        if title in held:
            continue
        data(k.post(f"/v1/knowledge-bases/{kb_id}/pages", json={"title": title, "text": text}), f"page {title}")
        say("MADE", f"{where}: {title}")
    if all(t in held for t, _ in docs):
        say("FOUND", f"{where}: {len(docs)} documents")


def create(p: httpx.Client, path: str, body: dict[str, Any], *, key: str, ids: list[str], what: str) -> httpx.Response:
    """Posts `body` under the first of `ids` that Knowledge still issues. A base that was deleted retires its id for
    good (409 id_retired), so the next id in the fixed list is tried; a later run walks the same list and finds the
    project or library saved under whichever id took."""
    for i in ids:
        made = p.post(path, json={**body, key: i})
        if made.status_code != 409 or "id_retired" not in made.text:
            return made
        say("SKIP", f"{what}: the id {i} belonged to a deleted base")
    sys.exit(f"FAIL  {what}: every id in {ids} belonged to a deleted base")


def spare(first: str, n: int = 5) -> list[str]:
    """`first` and the next ids after it, each the same length, for when a deleted base retired the ones before."""
    stem = first.rstrip("0123456789")
    width = len(first) - len(stem)
    if width:
        start = int(first[len(stem) :])
        return [f"{stem}{start + i:0{width}d}" for i in range(n)]
    return [first, *(f"{first}_{i}" for i in range(2, n + 1))]


def sign_in() -> str:
    signed = data(
        httpx.post(f"{PLATFORM}/v1/auth/sign-in", json={"email": LEAD, "password": PASSWORD}, timeout=20), "sign in"
    )
    return str(signed["token"])


class Session(httpx.Auth):
    """One sign-in shared by both clients. Writes such as a policy or a new knowledge base move the permission
    version, after which the old token is refused as permissions_changed; the call is then sent once more on a fresh
    sign-in."""

    requires_response_body = True

    def __init__(self) -> None:
        self.token = sign_in()

    def auth_flow(self, request: httpx.Request):  # type: ignore[no-untyped-def]
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401 and "permissions_changed" in response.text:
            self.token = sign_in()
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request


def staging_gate(p: httpx.Client) -> None:
    """Prints where the run would write and stops unless CONFIRM names the signed-in account."""
    me = data(p.get("/v1/me"), "who is signed in")
    user = me.get("user") or {}
    email = user.get("email")
    team = next((t for t in me.get("teams", []) if t.get("id") == TEAM), None)
    team_name = team.get("name") if team else "not a member"
    print(f"  origin  {ORIGIN}\n  account {email} ({user.get('name')})\n  team    {team_name} ({TEAM})")
    if not email:
        sys.exit("FAIL  staging did not say who is signed in; nothing was written")
    if team is None:
        sys.exit("FAIL  the staging admin is not a member of the roles team in staging-roles.env; nothing was written")
    confirm = os.environ.get("CONFIRM") or ""
    if confirm != email:
        sys.exit(f"STOP  dry run, nothing written. To seed this team: make demo-risk ENV=staging CONFIRM={email}")


def main() -> None:
    auth = Session()
    h = {"X-Team-Id": TEAM} if TEAM else {}
    with (
        httpx.Client(base_url=PLATFORM, headers=h, auth=auth, timeout=120) as p,
        httpx.Client(base_url=KB, headers=h, auth=auth, timeout=120) as k,
    ):
        if STAGING:
            staging_gate(p)
        source = data(p.get("/v1/risk/portfolio"), "the portfolio", ok=(200, 404))
        if not source or source.get("source") != "stored":
            sys.exit(
                "FAIL  the stack serves the sample portfolio; start it with OPS_FLAGS=risk_area "
                "OPS_RISK_SOURCE=stored (make demo-risk does)"
            )

        held = next(
            (x.get("value") for x in data(p.get("/v1/policies"), "policies") if x.get("key") == "riskBusinessLines"),
            None,
        )
        mine = next(iter(held.values()), []) if isinstance(held, dict) else []
        if all(line in mine for line in LINES):
            say("FOUND", f"business lines {', '.join(LINES)}")
        else:
            data(
                p.put("/v1/policies/riskBusinessLines", json={"value": [*mine, *(x for x in LINES if x not in mine)]}),
                "business lines",
            )
            say("MADE", f"business lines {', '.join(LINES)}")

        made = create(p, "/v1/risk/corpus", {}, key="requestId", ids=spare(CORPUS_REQUEST), what="the Policy library")
        corpus = data(made, "the Policy library")
        say("OK", f"Policy library {corpus['state']}")
        pages(k, corpus["kbId"], POLICIES, "Policy library")

        # A project is found by its name, since an earlier run may have saved it under a spare id.
        saved = {str(x["name"]): str(x["id"]) for x in source.get("projects", [])}
        for spec in PROJECTS:
            if spec["name"] in saved:
                hub = data(p.get(f"/v1/risk/projects/{saved[spec['name']]}/hub"), f"project {spec['name']}")
                kb_id = hub["kbId"]
                say("FOUND", f"project {spec['name']}")
            else:
                body = {key: spec[key] for key in ("name", "kind", "businessLine", "usesAi")}
                made = create(
                    p, "/v1/risk/projects", body, key="id", ids=spare(spec["id"]), what=f"project {spec['name']}"
                )
                kb_id = data(made, f"project {spec['name']}")["kbId"]
                say("MADE", f"project {spec['name']}")
            pages(k, kb_id, spec["docs"], spec["name"])

        answer = data(p.post("/v1/risk/answers", json={"question": PROBE}), "a test question to the Policy library")
        if answer.get("shape") != "answer_with_citations":
            fix = (
                "ask whoever owns staging's models to check the bank-standard alias"
                if STAGING
                else ("point bank-standard at a real model: make demo-model ALIAS=bank-standard MODEL=gpt-5.4-mini")
            )
            sys.exit(f"FAIL  the model wrote no answer (shape {answer.get('shape')}); {fix}")
        say("OK", "the Policy library answers with citations")

    if STAGING:
        print(f"\nReady. Open {CONSOLE} and sign in as {LEAD} (staging-roles.env).")
    else:
        print(f"\nReady. Open {CONSOLE} and choose Sign in as a demo person, then Priya Shah ({LEAD}).")


if __name__ == "__main__":
    main()
