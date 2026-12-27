"""The Zendesk help centre plugin against the fake help centre a dev stack runs, in process, by failure mode: the
knowledge-source contract kb-service relies on, a listing that leaves its picked categories or names an article only a
user segment may read, an article in two languages, an edit a changes pass misses, a fetch of an article that must not
be read, and an attachment."""

from __future__ import annotations

import base64
import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from ops_plugin_sdk import BadInput, NotFound
from ops_plugin_sdk.testing import Fake, call, knowledge_contract

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "builtin-plugins"))
sys.path.insert(0, str(ROOT / "services/tools-service/scripts"))
plugin: Any = importlib.import_module("ops_plugin_zendesk").plugin
zendesk: Any = importlib.import_module("fake_apps.zendesk")
sample: Any = importlib.import_module("fake_apps.sample")

SETTINGS = {"site_url": "https://acme.zendesk.test"}
LOANS: dict[str, Any] = {"categories": ["501"]}
FRENCH = ("Frais 2026", "<h1>Frais 2026</h1><p>Les frais de retard sont de 25 dollars.</p>")
AFTER = f"<h1>{sample.FEES}</h1><p>{sample.FEE_AFTER}</p>"


class HelpCentre:
    """The sample help centre, two articles a page, and the plugin's tools run against it."""

    def __init__(self) -> None:
        self.site = zendesk.FakeZendesk(page_size=2)
        sample.load_zendesk(self.site)
        self.kit = Fake(client=httpx.Client(transport=httpx.MockTransport(self.site)), token="t")

    def pages(self, tool: str, source: dict[str, Any], cursor: str | None = None) -> list[dict[str, Any]]:
        """Every page a listing or changes tool answers, following `next_cursor`."""
        out: list[dict[str, Any]] = []
        while len(out) < 20:
            args: dict[str, Any] = {"source": source, **({"cursor": cursor} if cursor else {})}
            page = call(plugin, tool, args, SETTINGS, self.kit)
            out.append(page)
            cursor = page.get("next_cursor")
            if not cursor:
                return out
        raise AssertionError(f"{tool} never reached its last page")

    def get(self, source: dict[str, Any], item: str, tag: str | None = None) -> Any:
        args: dict[str, Any] = {"source": source, "id": item, **({"tag": tag} if tag else {})}
        return call(plugin, "get_article", args, SETTINGS, self.kit)

    def edit(self, article_id: int) -> None:
        """An edit made two minutes from now, so it is after any time a listing before it noted."""
        self.site.edit(article_id, AFTER, when=datetime.now(UTC) + timedelta(minutes=2))


def items(pages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for page in pages for row in page["items"]}


def skipped(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in pages:
        out += page.get("skipped") or []
    return out


def pages_end_with_a_cursor(pages: list[dict[str, Any]]) -> bool:
    return bool(pages[-1].get("cursor")) and "next_cursor" not in pages[-1]


def test_the_help_centre_source_keeps_the_knowledge_contract() -> None:
    help_centre = HelpCentre()

    def change() -> str:
        help_centre.edit(1101)
        return "1101:en-us"

    def delete() -> str:
        help_centre.site.remove(2101)
        return "2101:en-us"

    problems = knowledge_contract(
        plugin, "help_center", help_centre.kit, settings=SETTINGS, values={"categories": ["501", "502"]},
        change=change, delete=delete,
    )  # fmt: skip
    assert problems == []


def test_a_listing_names_only_the_picked_categorys_articles_and_skips_one_a_user_segment_reads() -> None:
    help_centre = HelpCentre()
    pages = help_centre.pages("list_articles", LOANS)
    assert len(pages) >= 2
    assert all(page.get("next_cursor") and "cursor" not in page for page in pages[:-1])
    assert pages_end_with_a_cursor(pages)

    listed = items(pages)
    assert {i: (row["title"], row["folder"]) for i, row in listed.items()} == {
        "1101:en-us": (sample.FEES, "Loan policies/Fees"),
        "1102:en-us": ("Fees 2025", "Loan policies/Fees"),
        "1201:en-us": ("Travel to branch audits", "Loan policies/Travel"),
        "1202:en-us": ("Travel expenses", "Loan policies/Travel"),
    }
    assert sum(len(page["items"]) for page in pages) == 4
    fees = listed["1101:en-us"]
    assert fees["url"] == "https://acme.zendesk.test/hc/en-us/articles/1101"
    assert fees["updated_at"] and fees["marker"]

    left_out = skipped(pages)
    assert [(row["id"], row["title"]) for row in left_out] == [("1103:en-us", sample.RESTRICTED)]
    assert "user segment" in left_out[0]["reason"]

    found = call(plugin, "list_categories", {"query": "LOAN"}, SETTINGS, help_centre.kit)
    assert found == {"scopes": [{"id": "501", "title": sample.LOAN, "kind": "category"}]}
    assert call(plugin, "list_categories", {"parent": "501"}, SETTINGS, help_centre.kit) == {"scopes": []}


def test_an_article_in_two_languages_is_two_items_and_only_the_default_language_when_none_is_picked() -> None:
    help_centre = HelpCentre()
    help_centre.site.translate(1101, "fr", *FRENCH)
    both: dict[str, Any] = {**LOANS, "languages": ["en-us", "fr"]}

    listed = items(help_centre.pages("list_articles", both))
    assert len(listed) == 5
    assert (listed["1101:en-us"]["title"], listed["1101:fr"]["title"]) == (sample.FEES, FRENCH[0])
    assert listed["1101:fr"]["url"] == "https://acme.zendesk.test/hc/fr/articles/1101"

    french = help_centre.get(both, "1101:fr")
    assert (french["title"], french["content"], french["metadata"]["locale"]) == (*FRENCH, "fr")
    english = help_centre.get(both, "1101:en-us")
    assert (english["title"], english["metadata"]) == (
        sample.FEES,
        {"category": "Loan policies", "section": "Fees", "locale": "en-us"},
    )
    assert english["content"] == sample.html(sample.by_title(sample.FEES))
    assert (english["mime"], english["encoding"], english["allowed"]) == ("text/html", "text", [])

    everywhere = items(help_centre.pages("list_articles", {}))
    restricted = int(sample.by_title(sample.RESTRICTED).id)
    assert sorted(everywhere) == sorted(f"{p.id}:en-us" for p in sample.PAGES if int(p.id) != restricted)


def test_a_changes_pass_names_the_edited_article_of_a_picked_category_and_no_other() -> None:
    help_centre = HelpCentre()
    cursor = help_centre.pages("list_articles", LOANS)[-1]["cursor"]
    assert items(help_centre.pages("list_article_changes", LOANS, cursor)) == {}
    marker = {i: help_centre.get(LOANS, i)["marker"] for i in ("1101:en-us", "1102:en-us")}

    for article in (1101, 1103, 2101):
        help_centre.edit(article)
    changes = help_centre.pages("list_article_changes", LOANS, cursor)
    assert pages_end_with_a_cursor(changes)
    assert list(items(changes)) == ["1101:en-us"]
    assert items(changes)["1101:en-us"]["folder"] == "Loan policies/Fees"
    assert [row["id"] for row in skipped(changes)] == ["1103:en-us"]
    assert "user segment" in skipped(changes)[0]["reason"]

    again = help_centre.get(LOANS, "1101:en-us", marker["1101:en-us"])
    assert sample.FEE_AFTER in again["content"] and again["marker"] != marker["1101:en-us"]
    assert help_centre.get(LOANS, "1102:en-us", marker["1102:en-us"]) == {"unchanged": True}


def test_an_article_that_must_not_be_read_is_not_found_and_a_malformed_id_is_bad_input() -> None:
    help_centre = HelpCentre()
    with pytest.raises(NotFound, match="user segment"):
        help_centre.get(LOANS, "1103:en-us")
    help_centre.site.remove(1102)
    for gone in ("1102:en-us", "9999:en-us", "1101:fr"):
        with pytest.raises(NotFound):
            help_centre.get(LOANS, gone)
    for malformed in ("1101", "fees:en-us", "att:1101", "att:1101:schedule"):
        with pytest.raises(BadInput):
            help_centre.get(LOANS, malformed)
    assert help_centre.get(LOANS, "1101:en-us")["title"] == sample.FEES


def test_attachments_are_children_only_when_asked_for_and_fetched_as_their_bytes() -> None:
    help_centre = HelpCentre()
    assert not help_centre.get(LOANS, "1101:en-us").get("children")

    with_files: dict[str, Any] = {**LOANS, "attachments": True}
    children = help_centre.get(with_files, "1101:en-us")["children"]
    assert [(c["id"], c["title"]) for c in children] == [("att:1101:9001", sample.ATTACHMENT)]
    assert children[0]["updated_at"] and children[0]["marker"]
    assert not help_centre.get(with_files, "1102:en-us").get("children")

    schedule = help_centre.get(with_files, "att:1101:9001")
    assert (schedule["mime"], schedule["encoding"]) == ("application/pdf", "base64")
    assert base64.b64decode(schedule["content"]) == sample.pdf(sample.ATTACHMENT_SAYS)
