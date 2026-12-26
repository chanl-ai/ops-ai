"""The risk team lab: the risk screens, the prototype, the deck and a Generate page, behind one shared password.

Runs inside the staging machine as one more process; Caddy sends /risk-lab to it. Every request needs HTTP basic
auth with the OPS_RISK_LAB_USER and OPS_RISK_LAB_KEY secrets; the browser asks once and resends them. Without both
set, every /risk-lab page answers 503 (only /health and the favicon answer), so a missing secret never opens the site.
A failed sign-in waits OPS_RISK_LAB_FAIL_DELAY_S and is logged with the user name and client address; after
OPS_RISK_LAB_MAX_FAILS (at most 10,000) failures from one caller (an IPv4 address or an IPv6 /64) within
OPS_RISK_LAB_FAIL_WINDOW_S, that caller is refused for OPS_RISK_LAB_LOCK_S, and after OPS_RISK_LAB_MAX_FAILS_ALL (at
most 10,000) from all callers every sign-in is refused for that long, except from a caller address that signed in with
the right key within that window. The lab does not start when one of those settings or the delay is not a finite number
in range (docs/background/risk-team-lab.md).

    OPS_RISK_LAB_USER=... OPS_RISK_LAB_KEY=... python3 -B experiments/risk-team/lab/server.py
    (port OPS_RISK_LAB_PORT, default 8790)
"""

from __future__ import annotations

import base64
import binascii
import heapq
import hmac
import html
import ipaddress
import json
import math
import os
import re
import sys
import threading
import time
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


# Content types by suffix from a fixed table, so no header value is taken from a request or a file name.
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".pdf": "application/pdf",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def content_type(name: str) -> str:
    return TYPES.get(Path(name).suffix.lower(), "application/octet-stream")


def credentials() -> tuple[str, str]:
    return os.environ.get("OPS_RISK_LAB_USER", ""), os.environ.get("OPS_RISK_LAB_KEY", "")


# The numeric settings: name -> (default, whether 0 is allowed). Each must be a finite number above 0 (the sign-in
# delay: 0 or more). 0 or a negative would lock every sign-in or none, nan would never reach its count, inf would never
# trip, a nan lock time cannot be sent as Retry-After, and a nan or negative delay makes time.sleep raise.
SETTINGS = {
    "OPS_RISK_LAB_MAX_FAILS": (10.0, False),
    "OPS_RISK_LAB_MAX_FAILS_ALL": (100.0, False),
    "OPS_RISK_LAB_FAIL_WINDOW_S": (600.0, False),
    "OPS_RISK_LAB_LOCK_S": (900.0, False),
    "OPS_RISK_LAB_FAIL_DELAY_S": (0.5, True),
}


def _valid_setting(name: str) -> float | None:
    """The setting's value (its default when unset or empty), or None when it is not an allowed finite number."""
    default, zero_ok = SETTINGS[name]
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return None
    return value if math.isfinite(value) and (value > 0 or (zero_ok and value == 0)) else None


def setting(name: str) -> float:
    # make_server refuses a bad value at start. This read is for a FailedTries built without it, where the default
    # keeps a lock on instead of letting a nan or an inf switch it off.
    value = _valid_setting(name)
    return SETTINGS[name][0] if value is None else value


def check_settings() -> None:
    """Stops the lab from starting on a bad setting. The message names the settings, never their values."""
    bad = [name for name in SETTINGS if _valid_setting(name) is None]
    if bad:
        raise SystemExit(
            "risk-lab: "
            + "; ".join(
                f"{name} must be a finite number, 0 or more"
                if SETTINGS[name][1]
                else f"{name} must be a positive finite number"
                for name in bad
            )
            + "; the lab did not start"
        )


def _printable(text: str, limit: int) -> str:
    # Text from a request header, made safe for one log line.
    return "".join(c if 32 < ord(c) < 127 else "?" for c in text)[:limit]


TABLE_CAP = 10_000  # callers each table holds at most
REFUSED_TEXT = {
    400: "The input was refused: it must be valid and must name only fields and sample files this generator knows.",
    413: f"The input is over {jobs.MAX_INPUT // 1024} KB.",
    429: "Another job is running; try again when it finishes.",
}


def caller_key(addr: str) -> str:
    """What failures are counted against: an IPv6 caller's /64 (one ordinary allocation, whose holder picks the low 64
    bits freely), an IPv4 caller's address, written one canonical way."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return addr
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class FailedTries:
    """Failed sign-ins: a count per caller (caller_key) within a window, then a lock-out for that caller, plus a count
    over all callers that locks every sign-in when address rotation would dodge the first. A caller that signed in with
    the right key within the window is held only by its own count, never by the one over all callers, so wrong tries
    from elsewhere cannot lock the key holder out. Nobody else is told whether a key is right while the lock holds
    (that would let a rotating caller keep guessing), so the lock still stops the guessing. Shared by the threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        self._until: dict[str, float] = {}
        self._signed_in: dict[str, float] = {}  # caller -> when it last signed in with the right key
        self._all: list[float] = []
        self._all_until = 0.0

    def locked_for(self, addr: str) -> float:
        key = caller_key(addr)
        with self._lock:
            now = time.monotonic()
            left = self._until.get(key, 0.0) - now
            if left <= 0:
                self._until.pop(key, None)
            overall = self._all_until - now
            last = self._signed_in.get(key)
            if last is not None and now - last < setting("OPS_RISK_LAB_FAIL_WINDOW_S"):
                overall = 0.0
            return max(left, overall, 0.0)

    def succeeded(self, addr: str) -> None:
        key = caller_key(addr)
        with self._lock:
            now = time.monotonic()
            if key not in self._signed_in:
                self._make_room(self._signed_in, now, lambda k: self._signed_in[k])
            self._signed_in[key] = now

    def failed(self, addr: str) -> None:
        key = caller_key(addr)
        window = setting("OPS_RISK_LAB_FAIL_WINDOW_S")
        lock_s = setting("OPS_RISK_LAB_LOCK_S")
        # Capped so the list of failures (reset at each trip) never holds more than TABLE_CAP, and so a very high
        # setting still trips at the cap instead of switching the rotation defence off.
        limit_all = min(setting("OPS_RISK_LAB_MAX_FAILS_ALL"), TABLE_CAP)
        tripped = False
        with self._lock:
            now = time.monotonic()
            self._all = [t for t in self._all if now - t < window] + [now]
            if len(self._all) >= limit_all:
                self._all_until, self._all, tripped = now + lock_s, [], True
            recent = [t for t in self._fails.get(key, []) if now - t < window] + [now]
            if len(recent) >= min(setting("OPS_RISK_LAB_MAX_FAILS"), TABLE_CAP):
                self._fails.pop(key, None)
                if key not in self._until:
                    self._make_room(self._until, now, lambda k: self._until[k])
                self._until[key] = now + lock_s
            else:
                if key not in self._fails:
                    self._make_room(self._fails, now, lambda k: len(self._fails[k]))
                self._fails[key] = recent
        if tripped:
            sys.stderr.write(
                f"risk-lab warning: {limit_all:g} failed sign-ins from all callers within {window:g}s; refusing every "
                f"sign-in for {lock_s:g}s except from callers that signed in within that window\n"
            )

    @staticmethod
    def _make_room(table: dict, now: float, rank) -> None:
        """Keeps a full table at TABLE_CAP by dropping the tenth that matters least (the lowest counts, the soonest
        expiring locks, the oldest sign-ins), so a flood of new callers never wipes a count that is building toward a
        lock."""
        if len(table) < TABLE_CAP:
            return
        for k in heapq.nsmallest(max(len(table) // 10, 1), table, key=rank):
            del table[k]


class LabServer(ThreadingHTTPServer):
    tries: FailedTries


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
    # Picked from the slide folder's listing: the name is only compared, never joined into a path.
    f = next((p for p in (STATIC["deck-files"] / "slides").glob("*.html") if p.stem == name), None)
    if f is None:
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
    server: LabServer

    def client(self) -> str:
        # Behind Caddy every connection comes from loopback, so Fly-Client-IP (added by Fly Proxy) is read only then.
        # Fly does not document that it replaces a value the caller sent, and a caller on Fly's private network reaches
        # Caddy without Fly Proxy and names its own; the count over all callers (FailedTries) still holds for them.
        peer = self.client_address[0]
        given = self.headers.get("Fly-Client-IP", "") if peer in ("127.0.0.1", "::1") else ""
        addr = given.strip() or peer
        return addr if all(c in "0123456789abcdefABCDEF:." for c in addr) and len(addr) <= 45 else "unknown"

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

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # http.server's own error page names the method and its library wording; the caller gets one fixed sentence.
        sys.stderr.write(f"risk-lab {code}: {_printable(message or '', 200)}\n")
        self.close_connection = True
        self.text(code, "The risk lab could not handle that request.")

    def allowed(self, _path: str) -> bool:
        user, k = credentials()
        if not (user and k):
            self.text(503, "The risk lab has no user and password set, so it is closed.")
            return False
        addr = self.client()
        locked = self.server.tries.locked_for(addr)
        if locked:
            sys.stderr.write(f"risk-lab sign-in refused: {addr} is locked out for {locked:.0f}s\n")
            self.send(
                429,
                b"Too many failed sign-ins from this address; try again later.",
                "text/plain; charset=utf-8",
                headers={"Retry-After": str(int(locked) + 1)},
            )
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
            self.server.tries.succeeded(addr)
            return True
        if given:
            # A browser's first request carries no Authorization header; only a try that sent one counts.
            name = _printable(u.decode(errors="replace"), 64)
            sys.stderr.write(f"risk-lab sign-in failed: user {name!r} from {addr}\n")
            self.server.tries.failed(addr)
            time.sleep(setting("OPS_RISK_LAB_FAIL_DELAY_S"))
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
            return self.send(200, (ASSETS / "mark.png").read_bytes(), TYPES[".png"])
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
        ctype = content_type(f.name)
        body = f.read_bytes()
        if narrow and ctype.startswith("text/html"):
            body = body.replace(b"</head>", NARROW_LINK, 1)
        return self.send(200, body, ctype)

    def download(self, rest: str) -> None:
        job_id, _, name = rest.partition("/")
        d = jobs.job_dir(job_id)
        if d is None:
            return self.text(404, "That job has been cleared; generate again.")
        # Picked from the job output's own listing: the asked name is only compared, so it cannot climb out.
        out = d / "out"
        asked = unquote(name)
        f = next(
            (
                p
                for p in out.rglob("*")
                if p.suffix in jobs.DOWNLOADS and p.is_file() and p.relative_to(out).as_posix() == asked
            ),
            None,
        )
        if f is None:
            return self.text(404, "Not found.")
        # The generators name their files; anything outside this set is replaced so the header stays one plain value.
        saved = f.name if re.fullmatch(r"[A-Za-z0-9._-]{1,120}", f.name) else f"download{f.suffix}"
        return self.send(
            200, f.read_bytes(), content_type(f.name), {"Content-Disposition": f'attachment; filename="{saved}"'}
        )

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if not path.startswith(PREFIX) or not self.allowed(path):
            if not path.startswith(PREFIX):
                self.text(404, "Not found.")
            return None
        if path != f"{PREFIX}/generate":
            return self.text(404, "Not found.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return self.text(400, "Content-Length must be a whole number of bytes.")
        if length > jobs.MAX_INPUT * 4:  # form encoding can triple the size of the text it carries
            return self.text(413, f"input is over {jobs.MAX_INPUT // 1024} KB")
        form = parse_qs(self.rfile.read(length).decode(errors="replace"), max_num_fields=8)
        kind = form.get("kind", ["proposal"])[0]
        brand = form.get("brand", ["forest"])[0]
        text = form.get("input", [""])[0]
        try:
            r = jobs.run(kind, text, brand)
        except jobs.Refused as e:
            # The reason can name server files or echo the input, so it goes to the log; the page gets a fixed sentence.
            sys.stderr.write(f"risk-lab refused: {_printable(str(e), 300)}\n")
            shown = REFUSED_TEXT.get(e.status, REFUSED_TEXT[400])
            note = f'<p role="alert"><b>Not run:</b> {html.escape(shown)}</p>'
            safe_kind = kind if kind in jobs.SAMPLES else "proposal"
            return self.send(
                e.status, generate_form(safe_kind, text, brand if brand in jobs.BRANDS else "forest", note)
            )
        if not r.ok:
            sys.stderr.write(f"risk-lab job {r.job_id} failed:\n{r.log[-2000:]}\n")
        return self.send(200 if r.ok else 422, result_page(r))

    def log_message(self, fmt: str, *args: object) -> None:
        # The method and status only: request lines and headers stay out of the log.
        sys.stderr.write(f"risk-lab {self.command} {args[1] if len(args) > 1 else ''}\n")


def make_server(port: int) -> LabServer:
    check_settings()
    srv = LabServer(("127.0.0.1", port), Handler)
    srv.tries = FailedTries()
    return srv


if __name__ == "__main__":
    port = int(os.environ.get("OPS_RISK_LAB_PORT", "8790"))
    if not all(credentials()):
        sys.stderr.write("risk-lab: OPS_RISK_LAB_USER or OPS_RISK_LAB_KEY is not set; every request will be refused\n")
    make_server(port).serve_forever()
