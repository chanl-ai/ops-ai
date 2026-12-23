#!/usr/bin/env python3
"""Blanks secrets in a use-case run's HAR files and Playwright traces so the evidence can go on a public pull request.

    python3 scripts/scrub_evidence.py <file.har | trace.zip> ...

A HAR loses the values of authorization, cookie, set-cookie and x-api-key headers, its cookie lists, request bodies, and
the values of token, code and key style query parameters. A trace loses what was typed into a field whose selector names
a password, a secret, a token, a key or a code (the value is also removed from the log lines that repeat it), the
session an init script carries, and the same header and query patterns wherever they appear in a script's own code.
Exits 1 when a file cannot be scrubbed, so the caller can drop it instead of keeping it unscrubbed.
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

REDACTED = "[redacted]"
HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
QUERY_KEYS = r"(?:[a-z_]*token|[a-z_]*key|code|secret|password|passwd|session|sig|signature|auth|jwt)"
QUERY = re.compile(rf"([?&;]{QUERY_KEYS}=)[^&\"'\\\s#;]*", re.I)
BEARER = re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=\-]+", re.I)
# A header written as code or JSON: authorization: 'x', "X-Api-Key": "x", with the quotes escaped or not.
HEADER_LITERAL = re.compile(
    r"((?:authorization|proxy-authorization|cookie|set-cookie|x-api-key)\\*[\"']?\s*[:=]\s*\\*[\"'])[^\"'\\]+", re.I
)
SECRET_FIELD = re.compile(r"pass|secret|token|key|otp|code|pin\b", re.I)
TYPED = {"fill", "type", "pressSequentially"}


def scrub_text(text: str) -> str:
    text = QUERY.sub(rf"\1{REDACTED}", text)
    text = BEARER.sub(rf"\1 {REDACTED}", text)
    return HEADER_LITERAL.sub(rf"\1{REDACTED}", text)


def scrub_har(har: dict[str, Any]) -> dict[str, Any]:
    for entry in har.get("log", {}).get("entries", []):
        for side in ("request", "response"):
            part = entry.get(side, {})
            for header in part.get("headers", []):
                if str(header.get("name", "")).lower() in HEADERS:
                    header["value"] = REDACTED
            for cookie in part.get("cookies", []):
                cookie["value"] = REDACTED
            if "postData" in part:
                part["postData"] = {"mimeType": part["postData"].get("mimeType", ""), "text": REDACTED}
            for query in part.get("queryString", []):
                if re.fullmatch(QUERY_KEYS, str(query.get("name", "")), re.I):
                    query["value"] = REDACTED
            if "url" in part:
                part["url"] = scrub_text(part["url"])
            if "redirectURL" in part:
                part["redirectURL"] = scrub_text(part["redirectURL"])
    return har


def typed_secrets(lines: list[str]) -> set[str]:
    found: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        params = event.get("params") or {}
        if (
            event.get("type") == "before"
            and event.get("method") in TYPED
            and SECRET_FIELD.search(str(params.get("selector", "")))
        ):
            value = params.get("value") or params.get("text")
            if value:
                found.add(str(value))
    return found


def scrub_trace_text(text: str) -> str:
    lines = text.split("\n")
    secrets = sorted(typed_secrets(lines), key=len, reverse=True)
    out = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            out.append(scrub_text(line))
            continue
        if event.get("method") == "addInitScript":
            event["params"] = {"redacted": True}
        out.append(scrub_text(json.dumps(event, separators=(",", ":"))))
    text = "\n".join(out)
    for secret in secrets:
        # The value as the trace writes it: inside a JSON string, so quotes and backslashes are escaped.
        text = text.replace(json.dumps(secret)[1:-1], REDACTED)
    return text


def scrub_known(text: str, secrets: list[str]) -> str:
    """Exact-match removal of every value the run knows is secret, raw and as escaped inside a JSON string."""
    for secret in sorted(set(secrets), key=len, reverse=True):
        if not secret:
            continue
        text = text.replace(secret, REDACTED).replace(json.dumps(secret)[1:-1], REDACTED)
    return text


def scrub_zip(path: Path, secrets: list[str]) -> None:
    tmp = path.with_suffix(path.suffix + ".scrub")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename.endswith((".trace", ".network", ".stacks")):
                text = scrub_trace_text(data.decode("utf-8", "replace"))
                data = scrub_known(text, secrets).encode()
            dst.writestr(info.filename, data)
    tmp.replace(path)


def scrub_file(path: Path, secrets: list[str]) -> None:
    if path.suffix == ".har":
        text = json.dumps(scrub_har(json.loads(path.read_text())), separators=(",", ":"))
        path.write_text(scrub_known(text, secrets))
    elif path.suffix == ".zip":
        scrub_zip(path, secrets)
    elif path.suffix == ".log":
        path.write_text(scrub_known(path.read_text(errors="replace"), secrets))
    else:
        raise ValueError(f"{path}: not a .har, .zip or .log")


def main(argv: list[str]) -> int:
    """With --secrets-stdin, a JSON list of exact secret values comes in on stdin (argv would show in `ps`)."""
    secrets: list[str] = []
    if "--secrets-stdin" in argv:
        argv = [a for a in argv if a != "--secrets-stdin"]
        secrets = [str(v) for v in json.load(sys.stdin)]
    failed = 0
    for name in argv:
        try:
            scrub_file(Path(name), secrets)
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            print(f"scrub_evidence: {name}: {error}", file=sys.stderr)
            failed = 1
    return failed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
