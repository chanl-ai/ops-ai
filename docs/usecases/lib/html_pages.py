"""HTML pages taken into a knowledge base with cleaning on, for the use cases that check what was indexed from a page:
as files in a file source (`knowledge`, `file_source`) or crawled from the fake help site (`website`, `site_source`).
Both read the page as HTML, drop page furniture and keep the main content only. Every call a use case checks goes to a
public kb-service route as the dev builder; no model is called."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fake_help_site import HelpSite, help_site
from usecase_harness import (
    PLUGINS_REPO,
    TOOLS_PORT,
    Kb,
    data,
    dev_user,
    every_page,
    in_team,
    kb,
    put_in_files,
    tools,
    until,
)

OWNER = "maya@harborpine.example"
CLEANING = {"furniture": True, "mainContent": True}
WEB_PLUGIN = PLUGINS_REPO / "plugins" / "web" / "src" / "ops_plugin_web"
Items = dict[str, dict[str, Any]]


@contextmanager
def knowledge(case: str) -> Generator[Kb]:
    """kb-service with its files-service and documents-service, on the run's own ports and database."""
    with tempfile.TemporaryDirectory(prefix=f"{case}-") as tmp, kb(Path(tmp) / "files") as k:
        yield k


@contextmanager
def website(case: str, pages: dict[str, str]) -> Generator[tuple[Kb, HelpSite]]:
    """kb-service beside a tools-service that reaches the fake help site serving `pages` (path to HTML): the website
    plugin is on for the team and a security admin has allowed the site's host, as for any new outside address."""
    if not WEB_PLUGIN.is_dir():
        raise SystemExit(f"FAIL the website plugin is not at {WEB_PLUGIN}; set OPS_PLUGINS_REPO")
    plugins = {"OPS_PLUGIN_PATHS": json.dumps([str(WEB_PLUGIN)])}
    with (
        tempfile.TemporaryDirectory(prefix=f"{case}-") as tmp,
        help_site() as site,
        tools(settings={**site.settings, **plugins}) as gw,
        kb(Path(tmp) / "files", env={**plugins, "OPS_TOOLS_URL": f"http://127.0.0.1:{TOOLS_PORT}"}) as k,
    ):
        site.pages = dict(pages)
        site.lastmod = dict.fromkeys(pages, "2026-11-01")
        security = dev_user("Nadia Petrov", team="team_security")
        host = site.base.removeprefix("https://")
        made(
            gw.post("/v1/egress/ranges", json={"value": site.range, "note": f"{case} site"}, headers=security),
            "allow the range",
        )
        made(gw.post("/v1/egress/hosts", json={"value": host, "note": case}, headers=security), "allow the host")
        made(
            gw.put("/v1/apps/plugin:opsai.web/team", json={"enabled": True}, headers=in_team("team_ops")),
            "turn the plugin on",
        )
        yield k, site


def made(res: Any, what: str) -> Any:
    """The data of a setup call, or the run stops as setup: a refused create is not a later FAIL on an empty id."""
    if res.status_code >= 300:
        raise SystemExit(f"FAIL {what}: {res.status_code} {res.text[:400]}")
    return data(res)


def settled(k: Kb, source_id: str, count: int) -> Items:
    """The source's documents by path, once `count` of them are each indexed or failed."""

    def done() -> Items | None:
        rows = {i["path"]: i for i in every_page(k, f"/v1/sources/{source_id}/items")}
        return rows if len(rows) >= count and all(r["status"] in ("indexed", "failed") for r in rows.values()) else None

    return until(done, timeout=120) or {i["path"]: i for i in every_page(k, f"/v1/sources/{source_id}/items")}


def file_source(k: Kb, name: str, pages: dict[str, str]) -> tuple[str, Items]:
    """A knowledge base reading a file source with cleaning on, holding `pages` (file name to HTML), synced. Returns
    the base's id and the source's documents by file name."""
    base = made(k.post("/v1/knowledge-bases", json={"name": name, "owner": OWNER}), "create the knowledge base")
    body = {"type": "file", "name": f"{name} pages", "owner": OWNER, "kbIds": [base["id"]], "cleaning": CLEANING}
    src = made(k.post("/v1/sources", json=body), "create the file source")
    ids = [put_in_files(k.files_url, file, html.encode(), mime="text/html") for file, html in pages.items()]
    made(k.post(f"/v1/sources/{src['id']}/files", json={"fileIds": ids}), "add the files")
    made(k.post(f"/v1/sources/{src['id']}/sync"), "sync the file source")
    return str(base["id"]), settled(k, src["id"], len(pages))


def default_source(k: Kb, name: str, files: dict[str, tuple[bytes, str]]) -> tuple[str, Items]:
    """A knowledge base reading a file source created with no cleaning choices, so it gets what a new source gets,
    holding `files` (file name to its bytes and type), synced. Returns the base's id and the documents by file name."""
    base = made(k.post("/v1/knowledge-bases", json={"name": name, "owner": OWNER}), "create the knowledge base")
    body = {"type": "file", "name": f"{name} files", "owner": OWNER, "kbIds": [base["id"]]}
    src = made(k.post("/v1/sources", json=body), "create the file source")
    ids = [put_in_files(k.files_url, file, content, mime=mime) for file, (content, mime) in files.items()]
    made(k.post(f"/v1/sources/{src['id']}/files", json={"fileIds": ids}), "add the files")
    made(k.post(f"/v1/sources/{src['id']}/sync"), "sync the file source")
    return str(base["id"]), settled(k, src["id"], len(files))


def pushed_item(k: Kb, base_id: str, name: str, body: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    """`body` pushed to a new push source of the base. Returns the push reply and the item it names, empty when the
    push was refused."""
    feed = made(k.post("/v1/sources", json={"type": "push", "name": name, "kbIds": [base_id]}), "create the feed")
    sent = k.post(f"/v1/sources/{feed['id']}/items", json=body)
    return sent, ((data(sent) or {}).get("item") or {}) if sent.status_code < 300 else {}


def site_source(k: Kb, site: HelpSite, name: str, include: list[str]) -> tuple[str, dict[str, Any], Items]:
    """A knowledge base reading a website source over the fake site's pages under `include`, synced. Returns the
    base's id, the source and its documents by path on the site."""
    base = made(k.post("/v1/knowledge-bases", json={"name": name, "owner": OWNER}), "create the knowledge base")
    values = {"start": [f"{site.base}/"], "include": include, "rate": 20}
    config = {"plugin": "opsai.web", "source": "site", "values": values}
    body = {"type": "tool", "name": f"{name} site", "config": config, "kbIds": [base["id"]]}
    src = made(k.post("/v1/sources", json=body), "create the website source")
    made(k.post(f"/v1/sources/{src['id']}/sync"), "sync the website source")
    taken = settled(k, src["id"], len(site.pages))
    return str(base["id"]), src, {path.removeprefix(site.base): item for path, item in taken.items()}


def pieces(k: Kb, item: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The pieces indexed from a document, as its page lists them; none for a document not taken in."""
    if not item:
        return []
    return data(k.get(f"/v1/items/{item['id']}"))["detail"]["chunks"]


def chunks(k: Kb, item: dict[str, Any] | None) -> list[str]:
    """The text of each piece indexed from a document."""
    return [c["text"] for c in pieces(k, item)]


def headings(k: Kb, item: dict[str, Any] | None) -> str:
    """Where each piece sits in its document, one line a piece: the headings its text is indexed under."""
    return "\n".join(c["location"] for c in pieces(k, item))


def search(k: Kb, kb_id: str, question: str) -> list[dict[str, Any]]:
    """The passages an agent's search of the base returns for `question`."""
    found = data(k.post("/v1/knowledge-bases/search", json={"kbIds": [kb_id], "question": question}))
    return (found or {}).get("passages") or []
