"""The risk team lab: the risk screens, the prototype, the deck and a Generate page, behind one shared password.

Runs inside the staging machine as one more process; Caddy sends /risk-lab to it. Every request needs HTTP basic
auth with the OPS_RISK_LAB_USER and OPS_RISK_LAB_KEY secrets; the browser asks once and resends them. Without both
set, every request is refused, so a missing secret never opens the site.

    OPS_RISK_LAB_USER=... OPS_RISK_LAB_KEY=... python3 -B experiments/risk-team/lab/server.py
    (port OPS_RISK_LAB_PORT, default 8790)
"""

from __future__ import annotations

import base64
import binascii
import hmac
import html
import json
import mimetypes
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jobs

PREFIX = "/risk-lab"
REALM = "Harborline risk lab"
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
ASSETS = jobs.LAB / "lab" / "assets"
# Design pages served as they are, drawn for desktop; each HTML page gets narrow.css so it fits a phone.
NARROW_AREAS = {"split-view", "reading-bake-off", "plans"}
NARROW_LINK = f'<link rel="stylesheet" href="{PREFIX}/assets/narrow.css"></head>'.encode()
STATIC["assets"] = ASSETS
# (href, thumbnail, title, sentence)
AREAS = [
    (
        "screens/overview.html",
        "screens",
        "Risk screens",
        "The risk team's workspace: register, reviews, evidence, drafting.",
    ),
    ("prototype/", "prototype", "Prototype", "Click through a risk assessment from intake to sign-off."),
    ("deck/", "deck", "Deck", "The story of the risk work, slide by slide."),
    ("generate", "generate", "Generate", "Turn sample data into a deck, a letter, a workbook or a loan agreement."),
]
DOC_AREAS = [
    ("split-view/document.html", "split-view", "Split view", "A pay stub beside every field read from it."),
    (
        "reading-bake-off/",
        "bake-off",
        "Reading bake-off",
        "How each way of reading a document scored on the same pages.",
    ),
    ("plans/documents-and-files/", "documents", "Document processing", "The full design: pages, mocks and research."),
]
SPLIT_CHIPS = [("index.html", "All documents"), ("types.html", "Document types"), ("upload.html", "Upload")]
FONTS = (
    '<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="stylesheet" '
    'href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono&display=swap">'
)
NOTE = "Illustrative data: Harborline and everyone in it are made up."


def credentials() -> tuple[str, str]:
    return os.environ.get("OPS_RISK_LAB_USER", ""), os.environ.get("OPS_RISK_LAB_KEY", "")


def page(title: str, body: str, back: bool = True) -> bytes:
    link = f'<a class="back" href="{PREFIX}/">&larr; Back to lab</a>' if back else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{html.escape(title)} · Harborline lab</title><link rel="icon" href="{PREFIX}/assets/mark.png">{FONTS}'
        f'<link rel="stylesheet" href="{PREFIX}/assets/lab.css"></head>'
        f'<body><header><div class="bar"><a href="{PREFIX}/">'
        f'<img src="{PREFIX}/assets/harborline.png" alt="Harborline"></a>{link}</div></header>'
        f"<main>{body}</main><footer>{NOTE}</footer></body></html>"
    ).encode()


def doc_areas() -> list[tuple[str, str, str, str]]:
    # plans/ is baked in at deploy time (experiments/bake-plans.sh); without it the card would lead to a 404.
    return [a for a in DOC_AREAS if not a[0].startswith("plans/") or STATIC["plans"].is_dir()]


def cards(areas: list[tuple[str, str, str, str]]) -> str:
    out = []
    for href, thumb, title, sentence in areas:
        chips = ""
        if href.startswith("split-view/"):
            chips = (
                '<div class="chips">'
                + "".join(f'<a href="{PREFIX}/split-view/{h}">{t}</a>' for h, t in SPLIT_CHIPS)
                + "</div>"
            )
        img = f'<img src="{PREFIX}/assets/thumbs/{thumb}.jpg" alt="" loading="lazy">'
        out.append(
            f'<div class="card"><a href="{PREFIX}/{href}" style="color:inherit;text-decoration:none;display:flex;'
            f'flex-direction:column;flex:1">{img}<div class="body"><b>{title}</b><span>{sentence}</span>'
            f'<span class="open" style="flex:0">Open &rarr;</span></div></a>{chips}</div>'
        )
    return "".join(out)


def home() -> bytes:
    return page(
        "Lab",
        '<section class="hero"><h1>Harborline lab</h1><p>Risk team prototypes and document processing, '
        "shown with illustrative data.</p></section>"
        f'<h2>Risk team</h2><div class="cards">{cards(AREAS)}</div>'
        f'<h2>Documents</h2><div class="cards">{cards(doc_areas())}</div>'
        f'<p class="lede" style="margin-top:24px">All risk screens are listed on the <a href="{PREFIX}/screens/">'
        "screens index</a>.</p>",
        back=False,
    )


def screens_index() -> bytes:
    rows = []
    for f in sorted(STATIC["screens"].glob("*.html")):
        if f.name == "index.html":
            continue
        m = re.search(r"<title>([^<]*)", f.read_text(errors="replace"))
        title = (m.group(1) if m else f.stem).replace(" · design mock", "")
        rows.append((f"screens/{f.name}", f"screen-{f.stem}", title, ""))
    return page(
        "Risk screens",
        f'<h1>Risk screens</h1><p class="lede">{len(rows)} screens of the risk team\'s workspace.</p>'
        f'<div class="cards">{cards(rows)}</div>',
    )


def deck_viewer() -> bytes:
    order = json.loads((STATIC["deck-files"] / "deck.json").read_text())["order"]
    frames = "".join(
        f'<div class="slide"><div class="n">Slide {i} of {len(order)}</div><iframe title="Slide {i}" loading="lazy" '
        f'src="{PREFIX}/deck/slide/{html.escape(s)}"></iframe></div>'
        for i, s in enumerate(order, 1)
    )
    return page("Deck", f'<h1>Deck</h1><p class="lede">{len(order)} slides.</p><div class="slides">{frames}</div>')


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


ICONS = {".pptx": "PPT", ".docx": "DOC", ".xlsx": "XLS", ".pdf": "PDF", ".html": "HTML"}


def generate_form(kind: str = "proposal", text: str | None = None, brand: str = "forest", note: str = "") -> bytes:
    text = jobs.SAMPLES[kind].read_text() if text is None else text
    kinds = "".join(
        f'<option value="{k}"{" selected" if k == kind else ""}>{t}</option>' for k, t in jobs.TITLES.items()
    )
    brands = "".join(
        f'<option value="{b}"{" selected" if b == brand else ""}>{b.title()}</option>' for b in jobs.BRANDS
    )
    samples = json.dumps({k: p.read_text() for k, p in jobs.SAMPLES.items()}).replace("</", "<\\/")
    return page(
        "Generate",
        f"""<h1>Generate</h1>
<p class="lede">Pick a generator, edit the sample input, press Generate. One job runs at a time, for at most 60
seconds; input is limited to 64 KB. No model is called.</p>{note}
<form method="post" action="{PREFIX}/generate" class="panel">
<div class="row"><label>Generator <select name="kind" id="kind">{kinds}</select></label>
<label>Brand <select name="brand">{brands}</select></label></div>
<textarea name="input" id="input" spellcheck="false" aria-label="Input">{html.escape(text)}</textarea>
<div class="row" style="margin:12px 0 0"><button type="submit" class="primary">Generate</button></div></form>
<script>const S={samples};document.getElementById('kind').addEventListener('change',e=>
document.getElementById('input').value=S[e.target.value]);</script>""",
    )


def result_page(r: jobs.Result) -> bytes:
    if not r.ok:
        return page(
            "Not generated",
            f'<h1>Generate</h1><p class="alert" role="alert">{html.escape(jobs.plain_error(r.log))}</p>'
            f'<p><a class="btn" href="{PREFIX}/generate">Try again</a></p>',
        )
    buttons = "".join(
        f'<a class="btn" href="{PREFIX}/files/{r.job_id}/{html.escape(f)}"><i>{ICONS.get(Path(f).suffix, "FILE")}</i>'
        f"{html.escape(Path(f).name)}</a>"
        for f in r.files
    )
    return page(
        "Generated",
        f'<h1>Generated</h1><p class="lede">{len(r.files)} files are ready. They are removed after 30 minutes.</p>'
        f'<div class="panel"><div class="files">{buttons}</div></div>'
        f'<p style="margin-top:16px"><a href="{PREFIX}/generate">Generate another</a></p>',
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

    def allowed(self, _path: str) -> bool:
        user, k = credentials()
        if not (user and k):
            self.text(503, "The risk lab has no user and password set, so it is closed.")
            return False
        given = self.headers.get("Authorization", "")
        try:
            pair = base64.b64decode(given[6:], validate=True) if given.startswith("Basic ") else b""
        except (binascii.Error, ValueError):
            pair = b""
        # Both halves are compared, so a wrong user takes as long to refuse as a wrong password.
        u, _, pw = pair.partition(b":")
        ok_user = hmac.compare_digest(u, user.encode())
        ok_key = hmac.compare_digest(pw, k.encode())
        if ok_user and ok_key and b":" in pair:
            return True
        self.send(
            401,
            b"The risk lab needs its user and password.",
            "text/plain; charset=utf-8",
            headers={"WWW-Authenticate": f'Basic realm="{REALM}"'},
        )
        return False

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/health":
            return self.text(200, "ok")
        if path in ("/favicon.ico", f"{PREFIX}/favicon.ico"):
            return self.send(200, (ASSETS / "mark.png").read_bytes(), "image/png")
        if not path.startswith(PREFIX) or not self.allowed(path):
            if not path.startswith(PREFIX):
                self.text(404, "Not found.")
            return None
        rest = path[len(PREFIX) :].lstrip("/")
        if rest == "":
            return self.send(200, home())
        if rest == "generate":
            return self.send(200, generate_form())
        if rest in ("screens/", "screens/index.html"):
            return self.send(200, screens_index())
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
            return self.static(STATIC[area], sub or "index.html", narrow=area in NARROW_AREAS)
        return self.text(404, "Not found.")

    do_HEAD = do_GET  # noqa: N815  the name http.server dispatches HEAD to

    def static(self, base: Path, sub: str, narrow: bool = False) -> None:
        f = (base / unquote(sub)).resolve()
        if f.is_dir() and (f / "index.html").is_file():
            f = f / "index.html"
        if not f.is_relative_to(base.resolve()) or not f.is_file():
            return self.text(404, "Not found.")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        body = f.read_bytes()
        if narrow and ctype == "text/html":
            body = body.replace(b"</head>", NARROW_LINK, 1)
        return self.send(200, body, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))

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
    if not all(credentials()):
        sys.stderr.write("risk-lab: OPS_RISK_LAB_USER or OPS_RISK_LAB_KEY is not set; every request will be refused\n")
    make_server(port).serve_forever()
