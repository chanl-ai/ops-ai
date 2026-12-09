"""Sets up a running local stack for a walk of the document view (journeys J4 to J6 and the converter-off line).

    OPS_PORT_OFFSET=11000 uv run python scripts/kb-walk-stack.py

What it makes, in team_ops, safe to run again (the base of the same name is rebuilt):
  - the `extract` model alias on the stack's scripted model, and the team's switch to send page pictures to a model;
  - a base "Document view walk" (rebuilt each run) with one push source whose AI steps the builder has
    approved, holding site-scan.pdf (a
    scanned page, read from its picture and marked as read by a model), a change log with no layout boxes, a decision
    note, a deck, and no-drawn-pages.docx (the Word file for the converter-off line);
  - a list of each document's card: the card is written by the model the stack points at, so a scripted model that
    answers no card leaves a document with the plain "no card" reason, and this script says which.
Walk it as p.shah (admin), r.menon (viewer); n.petrov (team_security) is another team and gets the not-found sentence.
No password or token is printed."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_as

ROOT = Path(__file__).resolve().parents[1]
BASE_NAME = "Document view walk"
SOURCE_NAME = "Walk files"
BUILDER = "j.richardson@harborpine.example"
ADMIN = "w.kamau@harborpine.example"
TEAM = "team_ops"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
CHANGE_LOG = (
    "# Claims intake redesign change log\n\nThe event queue moved to three regions on 14 October.\n\n"
    "Replay after an outage is tested every quarter.\n"
)


def office(function: str) -> bytes:
    """A deck or Word file from the use cases' own builders, so every layer opens the same files."""
    script = ROOT / "docs/usecases/kb-service/scripts/test-uc-957-api.py"
    code = (
        "import base64, importlib.util, sys\n"
        "s = importlib.util.spec_from_file_location('a', sys.argv[1]); m = importlib.util.module_from_spec(s)\n"
        f"s.loader.exec_module(m); print(base64.b64encode(m.{function}()).decode())"
    )
    out = subprocess.run(
        ["uv", "run", "--quiet", "python", "-c", code, str(script)],
        cwd=ROOT / "services/documents-service",
        env={**os.environ, "PYTHONPATH": str(ROOT / "docs/usecases/lib")},
        capture_output=True,
        text=True,
        check=True,
    )
    return base64.b64decode(out.stdout.strip())


def sign_in(platform: str, email: str) -> dict[str, str]:
    """The person's session through the real password sign-in, with the dev demo password of the seeded people."""
    r = httpx.post(f"{platform}/v1/auth/sign-in", json={"email": email, "password": "northfield-demo"}, timeout=30)
    r.raise_for_status()
    return {"token": r.json()["data"]["token"]}


def scan_pdf() -> bytes:
    """The scanned page, made new on each run: a reading is kept by the file's digest, so a file read once before the
    picture model was cleared would keep its old "not cleared" result."""
    return (ROOT / "packages/ops_ingest/tests/fixtures/scanned.pdf").read_bytes() + f"\n%walk {time.time()}\n".encode()


def word_file(tag: str = "") -> bytes:
    """A short Word file of its own text (a copy of another file's content is refused as a duplicate); a `tag` makes
    its bytes new, so no reading kept by digest applies to it."""
    code = (
        "import base64, io\nfrom docx import Document\nd = Document()\n"
        "d.add_heading('Intake handover', 1)\n"
        "d.add_paragraph('Handover notes: the night queue is checked by Omar Haddad at six in the morning.')\n"
        "d.add_paragraph('Escalate a stuck claim to the duty manager before eight.')\n"
        f"d.add_paragraph('Walk copy {tag}.')\n"
        "b = io.BytesIO(); d.save(b); print(base64.b64encode(b.getvalue()).decode())"
    )
    out = subprocess.run(
        ["uv", "run", "--quiet", "python", "-c", code],
        cwd=ROOT / "services/documents-service",
        capture_output=True,
        text=True,
        check=True,
    )
    return base64.b64decode(out.stdout.strip())


def add_word_file() -> int:
    """Pushes one new Word file into the walk source that exists, for a walk with the converter stopped."""
    urls = api_as.addresses("local")
    builder = sign_in(urls["platform"], BUILDER)
    kb = urls["kb"]
    h = {"Authorization": f"Bearer {builder['token']}", "X-Team-Id": TEAM}
    with httpx.Client(timeout=120, headers=h) as http:
        walk = [s for s in http.get(f"{kb}/v1/sources").json()["data"]["data"] if s["name"] == SOURCE_NAME]
        source = walk[-1]
        name = f"not-drawn-{int(time.time())}.docx"
        body = {"name": name, "content": base64.b64encode(word_file(str(time.time()))).decode(), "mime": DOCX}
        made = http.post(f"{kb}/v1/sources/{source['id']}/items", json=body)
        made.raise_for_status()
        print(f"{name}: item {made.json()['data']['item']['id']}")
    return 0


def main() -> int:
    if not os.environ.get("OPS_PORT_OFFSET"):
        # Without an offset this is the shared stack, where the script would change the page-picture policy, add a model
        # alias version and delete a base that other people use.
        raise SystemExit("refused: set OPS_PORT_OFFSET to a lane stack's offset; this script changes policy and models")
    if "--add-word-file" in sys.argv:
        return add_word_file()
    urls = api_as.addresses("local")
    admin = sign_in(urls["platform"], ADMIN)

    def headers(session: dict[str, str]) -> dict[str, str]:
        return {"Authorization": f"Bearer {session['token']}", "X-Team-Id": TEAM}

    with httpx.Client(timeout=120) as http:

        def call(method: str, url: str, session: dict[str, str], body: object = None) -> dict:
            r = http.request(method, url, headers=headers(session), json=body)
            if r.status_code >= 400:
                raise SystemExit(f"{method} {url}: {r.status_code} {r.text[:200]}")
            return r.json().get("data") or {}

        models, kb, platform = urls["models"], urls["kb"], urls["platform"]
        fake = f"http://127.0.0.1:{int(os.environ.get('OPS_FAKE_OPENAI_PORT') or 8746 + int(os.environ.get('OPS_PORT_OFFSET') or 0))}/v1"  # noqa: E501
        aliases = call("GET", f"{models}/v1/models/aliases", admin)
        listed = aliases.get("data", aliases) if isinstance(aliases, dict) else aliases
        extract = next((a for a in (listed if isinstance(listed, list) else []) if a.get("name") == "extract"), None)
        if extract is None:
            provider = call(
                "POST",
                f"{models}/v1/models/providers",
                admin,
                {"name": "walk-fake", "type": "openai-compatible", "baseUrl": fake},
            )
            call(
                "POST",
                f"{models}/v1/models/aliases",
                admin,
                {
                    "name": "extract",
                    "providerId": provider["id"],
                    "modelId": "default",
                    "images": True,
                    "clearedSensitivity": "confidential",
                    "inputPerMillion": "1.25",
                    "outputPerMillion": "10",
                },
            )
        elif not extract.get("images"):
            # A page picture goes only to a model alias that is cleared for images; the stack's own alias is not.
            call(
                "POST",
                f"{models}/v1/models/aliases/extract/versions",
                admin,
                {
                    "providerId": extract["providerId"],
                    "modelId": extract["modelId"],
                    "images": True,
                    "clearedSensitivity": extract.get("clearedSensitivity") or "confidential",
                    "inputPerMillion": "0.25",
                    "outputPerMillion": "2",
                },
            )
        call("PUT", f"{platform}/v1/policies/pageImages", admin, {"value": True})

        # Signed in after the policy change: it changes permissions, which stales a session issued before it.
        builder = sign_in(platform, BUILDER)
        # A walk always starts from the same state: an earlier base of this name and its source are removed first.
        for old in call("GET", f"{kb}/v1/knowledge-bases", builder).get("data") or []:
            if old["name"] == BASE_NAME:
                for s in call("GET", f"{kb}/v1/sources", builder).get("data") or []:
                    if s["name"] == SOURCE_NAME and old["id"] in (s.get("kbIds") or []):
                        http.delete(f"{kb}/v1/sources/{s['id']}", headers=headers(builder))
                http.delete(f"{kb}/v1/knowledge-bases/{old['id']}", headers=headers(builder))
        base = call("POST", f"{kb}/v1/knowledge-bases", builder, {"name": BASE_NAME, "owner": BUILDER})
        source = call("POST", f"{kb}/v1/sources", builder, {"type": "push", "name": SOURCE_NAME, "kbIds": [base["id"]]})
        call(
            "PATCH",
            f"{kb}/v1/sources/{source['id']}",
            builder,
            {"ingest": {"strategies": ["structure", "faq"], "model": "extract"}},
        )
        # The `extract` alias reaches the stack's scripted model server, which writes the cards. Approved before the files arrive, so each is indexed with its card.  # noqa: E501
        call("POST", f"{kb}/v1/sources/{source['id']}/ai-approval", builder, {"decision": "approve"})
        files = [
            (
                "site-scan.pdf",
                scan_pdf(),
                "application/pdf",
            ),
            ("claims-intake-change-log.md", CHANGE_LOG.encode(), "text/markdown"),
            ("decision-note.docx", office("note"), DOCX),
            ("project-update.pptx", office("deck"), PPTX),
            ("no-drawn-pages.docx", word_file(), DOCX),
        ]
        ids: dict[str, str] = {}
        for name, content, mime in files:
            made = call(
                "POST",
                f"{kb}/v1/sources/{source['id']}/items",
                builder,
                {"name": name, "content": base64.b64encode(content).decode(), "mime": mime},
            )
            ids[name] = (made.get("item") or {}).get("id", "")
        # Decks and Word files are read by documents-service first; the cards follow when the readings finish.
        for _ in range(18):
            time.sleep(5)
            if all(call("GET", f"{kb}/v1/items/{i}/card", builder).get("status") == "done" for i in ids.values() if i):
                break
        print(f"base: {base['id']} ({BASE_NAME}), source: {source['id']}")
        for name, item in ids.items():
            card = call("GET", f"{kb}/v1/items/{item}/card", builder) if item else {}
            print(
                f"{name}: item {item}; card {card.get('status')}"
                + (
                    f" ({card.get('reason')})"
                    if card.get("status") != "done"
                    else f" ({card.get('type')}, {len(card.get('claims') or [])} claims)"
                )
            )
    print("Walk as p.shah (admin) and r.menon (viewer); n.petrov is in another team and gets the not-found sentence.")
    print(
        "no-drawn-pages.docx is drawn while the converter is up; stop the converter and restart documents-service to walk its converter-off line."  # noqa: E501
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
