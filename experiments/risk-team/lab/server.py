"""The risk team lab: the risk screens, the prototype, the deck and a Generate page, behind one shared password.

Runs inside the staging machine as one more process; Caddy sends /risk-lab to it. The password is the
OPS_RISK_LAB_KEY secret. Without it set, every request is refused, so a missing secret never opens the site.
Signing in is the opsai-view gate's pattern: open /risk-lab/__login/<password> once and a cookie scoped to /risk-lab
carries it after that.

    OPS_RISK_LAB_KEY=... python3 -B experiments/risk-team/lab/server.py     (port OPS_RISK_LAB_PORT, default 8790)
"""

from __future__ import annotations

import hmac
import html
import json
import mimetypes
import os
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs

PREFIX = "/risk-lab"
COOKIE = "risklab"
PAGES = jobs.LAB / "pages"
DOCS = jobs.LAB.parent / "documents-split-view"
STATIC = {
    "screens": PAGES / "screens",
    "prototype": PAGES / "prototype",
    "deck-files": PAGES / "deck" / "project",
    "split-view": DOCS / "split-view",
    "reading-bake-off": DOCS / "reading-bake-off",
    "plans": jobs.LAB.parent / "plans",
}
AREAS = [
    (
        "screens/",
        "Risk screens",
        "The risk team's workspace in Ops AI: register, reviews, evidence, drafting and releases.",
    ),
    ("prototype/", "Prototype", "The clickable risk assessment prototype."),
    ("deck/", "Deck", "The deck that walks through the risk work, slide by slide."),
    ("generate", "Generate", "Make a deck, a letter, a workbook or a loan agreement from sample data you can edit."),
]
DOC_AREAS = [
    (
        "plans/documents-and-files/",
        "Document processing",
        "The documents design: pages, mocks, research and the reading results.",
    ),
    (
        "split-view/",
        "Document split view",
        "The document page mocks: a file beside what was read from it, the types and upload.",
    ),
    ("reading-bake-off/", "Reading bake-off", "How each way of reading a document did on the same sample pages."),
]
STYLE = """body{font:15px/1.5 system-ui,sans-serif;margin:0;background:#f7f8fa;color:#0b1f3a}
main{max-width:960px;margin:0 auto;padding:24px 16px}h1{font-size:22px;margin:0 0 4px}
a{color:#14457a}.cards{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));margin-top:16px}
.card{display:block;background:#fff;border:1px solid #d6e2f0;border-radius:8px;padding:16px;text-decoration:none}
.card b{display:block;margin-bottom:4px}
textarea{width:100%;min-height:360px;font:13px/1.4 ui-monospace,monospace;box-sizing:border-box}
select,button{font:inherit;padding:6px 10px}
pre{white-space:pre-wrap;background:#fff;border:1px solid #d6e2f0;padding:12px;font-size:12px}
.slide{width:100%;aspect-ratio:16/9;border:1px solid #d6e2f0;background:#fff;margin:0 0 16px}"""


def key() -> str:
    return os.environ.get("OPS_RISK_LAB_KEY", "")


def page(title: str, body: str) -> bytes:
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,'
        f'initial-scale=1"><title>{html.escape(title)}</title><style>{STYLE}</style></head><body><main>'
        f'<p><a href="{PREFIX}/">Harborline risk lab</a></p>{body}</main></body></html>'
    ).encode()


def doc_areas() -> list[tuple[str, str, str]]:
    # plans/ is baked in at deploy time (experiments/bake-plans.sh); without it the card would lead to a 404.
    return [a for a in DOC_AREAS if not a[0].startswith("plans/") or STATIC["plans"].is_dir()]


def cards(areas: list[tuple[str, str, str]]) -> str:
    return "".join(f'<a class="card" href="{PREFIX}/{href}"><b>{t}</b>{d}</a>' for href, t, d in areas)


def home() -> bytes:
    return page(
        "Risk lab",
        "<h1>Harborline risk lab</h1><p>Prototypes with made-up data. Nothing here is the product.</p>"
        f'<h2>Risk team</h2><div class="cards">{cards(AREAS)}</div>'
        f'<h2>Documents</h2><div class="cards">{cards(doc_areas())}</div>',
    )


def deck_viewer() -> bytes:
    order = json.loads((STATIC["deck-files"] / "deck.json").read_text())["order"]
    frames = "".join(
        f'<iframe class="slide" title="{html.escape(s)}" loading="lazy" src="{PREFIX}/deck/slide/{html.escape(s)}">'
        "</iframe>"
        for s in order
    )
    return page("Deck", f"<h1>Deck</h1><p>{len(order)} slides.</p>{frames}")


def deck_slide(name: str) -> bytes | None:
    f = STATIC["deck-files"] / "slides" / f"{name}.html"
    if not name.replace("-", "").isalnum() or not f.is_file():
        return None
    css = (STATIC["deck-files"] / "deck.css").read_text()
    return (
        f'<!doctype html><html><head><meta charset="utf-8"><style>{css}\nhtml,body{{margin:0;overflow:hidden}}'
        "section{width:1920px;height:1080px;transform-origin:0 0;position:relative}aside{display:none}"
        "</style></head><body>"
        f"{f.read_text()}<script>const s=document.querySelector('section');const fit=()=>s.style.transform="
        "`scale(${innerWidth/1920})`;fit();addEventListener('resize',fit)</script></body></html>"
    ).encode()


def generate_form(kind: str = "proposal", text: str | None = None, brand: str = "forest", note: str = "") -> bytes:
    text = jobs.SAMPLES[kind].read_text() if text is None else text
    kinds = "".join(
        f'<option value="{k}"{" selected" if k == kind else ""}>{t}</option>' for k, t in jobs.TITLES.items()
    )
    brands = "".join(f"<option{' selected' if b == brand else ''}>{b}</option>" for b in jobs.BRANDS)
    samples = json.dumps({k: p.read_text() for k, p in jobs.SAMPLES.items()}).replace("</", "<\\/")
    return page(
        "Generate",
        f"""<h1>Generate</h1>
<p>Pick a generator, edit the sample input, press Generate. One job runs at a time, for at most 60 seconds; input is
limited to 64 KB. No model is called.</p>{note}
<form method="post" action="{PREFIX}/generate">
<p><label>Generator <select name="kind" id="kind">{kinds}</select></label>
<label>Brand <select name="brand">{brands}</select></label></p>
<textarea name="input" id="input" spellcheck="false" aria-label="Input">{html.escape(text)}</textarea>
<p><button type="submit">Generate</button></p></form>
<script>const S={samples};document.getElementById('kind').addEventListener('change',e=>
document.getElementById('input').value=S[e.target.value]);</script>""",
    )


def result_page(r: jobs.Result) -> bytes:
    links = "".join(
        f'<li><a href="{PREFIX}/files/{r.job_id}/{html.escape(f)}">{html.escape(f)}</a></li>' for f in r.files
    )
    head = f"<h2>Files</h2><ul>{links}</ul>" if r.ok else "<h2>Not generated</h2>"
    return page(
        "Generated",
        f"<h1>Generate</h1>{head}<details{'' if r.ok else ' open'}><summary>Log</summary>"
        f'<pre>{html.escape(r.log)}</pre></details><p><a href="{PREFIX}/generate">Generate another</a></p>',
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "risk-lab"
    sys_version = ""

    def send(
        self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8", headers: dict | None = None
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def text(self, status: int, msg: str) -> None:
        self.send(status, msg.encode(), "text/plain; charset=utf-8")

    def allowed(self, path: str) -> bool:
        k = key()
        if not k:
            self.text(503, "The risk lab has no password set, so it is closed.")
            return False
        login = f"{PREFIX}/__login/"
        if path.startswith(login):
            if hmac.compare_digest(unquote(path[len(login) :]).encode(), k.encode()):
                cookie = f"{COOKIE}={k}; Path={PREFIX}; Max-Age=2592000; Secure; HttpOnly; SameSite=Lax"
                self.send(302, b"", headers={"Location": f"{PREFIX}/", "Set-Cookie": cookie})
            else:
                self.text(401, "Wrong password.")
            return False
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        if COOKIE in jar and hmac.compare_digest(jar[COOKIE].value.encode(), k.encode()):
            return True
        self.text(401, f"Open {PREFIX}/__login/<password> first.")
        return False

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            return self.text(200, "ok")
        if not path.startswith(PREFIX) or not self.allowed(path):
            if not path.startswith(PREFIX):
                self.text(404, "Not found.")
            return None
        rest = path[len(PREFIX) :].lstrip("/")
        if rest == "":
            return self.send(200, home())
        if rest == "generate":
            return self.send(200, generate_form())
        if rest in ("deck", "deck/"):
            return self.send(200, deck_viewer())
        if rest.startswith("deck/slide/"):
            body = deck_slide(rest[len("deck/slide/") :])
            return self.send(200, body) if body else self.text(404, "No such slide.")
        if rest.startswith("files/"):
            return self.download(rest[len("files/") :])
        area, slash, sub = rest.partition("/")
        if area in STATIC and not slash:
            return self.send(301, b"", headers={"Location": f"{PREFIX}/{area}/"})
        if area in STATIC:
            return self.static(STATIC[area], sub or "index.html")
        return self.text(404, "Not found.")

    do_HEAD = do_GET  # noqa: N815  the name http.server dispatches HEAD to

    def static(self, base: Path, sub: str) -> None:
        f = (base / unquote(sub)).resolve()
        if f.is_dir() and (f / "index.html").is_file():
            f = f / "index.html"
        if not f.is_relative_to(base.resolve()) or not f.is_file():
            return self.text(404, "Not found.")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        return self.send(200, f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))

    def download(self, rest: str) -> None:
        job_id, _, name = rest.partition("/")
        d = jobs.job_dir(job_id)
        if d is None:
            return self.text(404, "That job has been cleared; generate again.")
        out = (d / "out").resolve()
        f = (out / unquote(name)).resolve()
        if not f.is_relative_to(out) or not f.is_file() or f.suffix not in jobs.DOWNLOADS:
            return self.text(404, "Not found.")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        return self.send(200, f.read_bytes(), ctype, {"Content-Disposition": f'attachment; filename="{f.name}"'})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if not path.startswith(PREFIX) or not self.allowed(path):
            if not path.startswith(PREFIX):
                self.text(404, "Not found.")
            return None
        if path != f"{PREFIX}/generate":
            return self.text(404, "Not found.")
        length = int(self.headers.get("Content-Length") or 0)
        if length > jobs.MAX_INPUT * 4:  # form encoding can triple the size of the text it carries
            return self.text(413, f"input is over {jobs.MAX_INPUT // 1024} KB")
        form = parse_qs(self.rfile.read(length).decode(errors="replace"), max_num_fields=8)
        kind = form.get("kind", ["proposal"])[0]
        brand = form.get("brand", ["forest"])[0]
        text = form.get("input", [""])[0]
        try:
            r = jobs.run(kind, text, brand)
        except jobs.Refused as e:
            note = f'<p role="alert"><b>Not run:</b> {html.escape(str(e))}</p>'
            safe_kind = kind if kind in jobs.SAMPLES else "proposal"
            return self.send(
                e.status, generate_form(safe_kind, text, brand if brand in jobs.BRANDS else "forest", note)
            )
        return self.send(200 if r.ok else 422, result_page(r))

    def log_message(self, fmt: str, *args: object) -> None:
        # The login path carries the password; log the method and status only.
        sys.stderr.write(f"risk-lab {self.command} {args[1] if len(args) > 1 else ''}\n")


def make_server(port: int) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    port = int(os.environ.get("OPS_RISK_LAB_PORT", "8790"))
    if not key():
        sys.stderr.write("risk-lab: OPS_RISK_LAB_KEY is not set; every request will be refused\n")
    make_server(port).serve_forever()
