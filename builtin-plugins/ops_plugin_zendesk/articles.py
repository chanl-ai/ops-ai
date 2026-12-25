"""Zendesk help centre articles as a knowledge source, over the Help Center API.

A source names categories by id and languages by locale; no category means every category, no language the help
centre's default one. An article in two languages is two items, so an item's id is `<article id>:<locale>`. The full
listing reads each language's articles (of each picked category), one page of the site's cursor paging a call, with
their sections and categories side-loaded for the folder. Changes are the incremental article export from a Unix
time, with every translation side-loaded; the export does not report an archived article, so the daily complete
listing finds those (`complete_list_days` in plugin.yaml).

Only an article everyone may read is taken in: one limited to a user segment is left out of the items, named in the
answer's `skipped` with the reason, and answers NOT_FOUND when fetched, so one that was held is let go.

Cursors: a listing pass carries `{"pass", "l", "c", "after"}`; its last page's `cursor` is the Unix time the pass
began less OVERLAP_S, which the next changes pass starts from. A changes pass carries the next page's address while
the export has more, and ends with the export's `end_time`.

An attachment is `att:<article id>:<attachment id>`, listed as a child of its article when the source asks for
attachments and read through the same get tool; a picture placed inside the article's text is not an attachment."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlsplit

from ops_plugin_sdk import BadInput, Context, NotFound, PluginError, Response, TooLarge, tool

API = "/api/v2/help_center"
LIMIT = 100
# tools-service refuses an answer larger than this.
MAX_BYTES = 25 * 1024 * 1024
# A listing pass may take minutes; the changes pass after it starts this long before the pass began.
OVERLAP_S = 60
ITEM_ID = re.compile(r"^([0-9]{1,20}):([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*)$")
ATTACHMENT_ID = re.compile(r"^att:([0-9]{1,20}):([0-9]{1,20})$")
CATEGORY_ID = re.compile(r"^[0-9]{1,20}$")
LOCALE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
TEXT_TYPES = ("application/json", "application/xml", "application/x-yaml", "text/")
LIMITED = "Only a user segment may read this article in Zendesk, so it is not taken in."
SIDELOADS = "sections,categories"


def _base(ctx: Context) -> str:
    return str(ctx.settings.site_url).rstrip("/")


def _fail(r: Response, what: str) -> PluginError:
    detail = ""
    try:
        said = r.json()
        detail = str(said.get("description") or said.get("error") or "")[:120]
    except (ValueError, AttributeError):
        pass
    return PluginError(f"{what} answered {r.status_code}{': ' + detail if detail else ''}.")


def _get(ctx: Context, url: str, what: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    r = ctx.http.get(url, params=params)
    if r.status_code in (404, 410):
        raise NotFound(f"{what} answered {r.status_code}.")
    if r.status_code >= 400:
        raise _fail(r, what)
    return cast(dict[str, Any], r.json())


def _onward(ctx: Context, link: str, under: str) -> str:
    """A next-page address the site named; refused unless it is on the site and under the path it continues."""
    site, named = urlsplit(_base(ctx)), urlsplit(link)
    if (named.scheme, named.netloc) != (site.scheme, site.netloc) or not named.path.startswith(under):
        raise BadInput("The cursor names a page outside this help centre.")
    return link


def _categories(source: dict[str, Any] | None) -> list[str]:
    ids = [str(c).strip() for c in cast(list[Any], (source or {}).get("categories") or []) if str(c).strip()]
    for c in ids:
        if not CATEGORY_ID.match(c):
            raise BadInput(f"{c[:40]!r} is not a category id.")
    return list(dict.fromkeys(ids))


def _languages(ctx: Context, source: dict[str, Any] | None) -> list[str]:
    """The source's languages in lower case; the help centre's default one when it names none."""
    named = [str(x).strip().lower() for x in cast(list[Any], (source or {}).get("languages") or []) if str(x).strip()]
    for code in named:
        if not LOCALE.match(code):
            raise BadInput(f"{code[:40]!r} is not a language code.")
    if named:
        return list(dict.fromkeys(named))
    found = _get(ctx, f"{_base(ctx)}{API}/locales", "The help centre's languages")
    default = str(found.get("default_locale") or "").lower()
    if not LOCALE.match(default):
        raise PluginError("The help centre named no default language.")
    return [default]


def _folders(data: dict[str, Any]) -> dict[int, tuple[str, str, str]]:
    """By section id: the category's id and name and the section's name, from an answer's side-loaded rows."""
    categories = cast(list[dict[str, Any]], data.get("categories") or [])
    names = {int(c["id"]): str(c.get("name") or c["id"]) for c in categories}
    out: dict[int, tuple[str, str, str]] = {}
    for s in cast(list[dict[str, Any]], data.get("sections") or []):
        category = int(s.get("category_id") or 0)
        out[int(s["id"])] = (str(category), names.get(category, ""), str(s.get("name") or s["id"]))
    return out


def _stamp(when: datetime) -> str:
    return f"{when.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


def _row(
    article: dict[str, Any], locale: str, said: dict[str, Any], folders: dict[int, tuple[str, str, str]]
) -> dict[str, Any]:
    """One item: `article` in `locale`, with the title, time and address `said` (the article or a translation) gives."""
    updated = str(said.get("updated_at") or article.get("updated_at") or _stamp(datetime.now(UTC)))
    row: dict[str, Any] = {
        "id": f"{article['id']}:{locale}",
        "title": str(said.get("title") or article.get("title") or article["id"]),
        "updated_at": updated,
        # The article's own time moves with any translation; the language's time is what this item's text follows.
        "marker": str(said.get("edited_at") or updated),
    }
    if url := said.get("html_url") or article.get("html_url"):
        row["url"] = str(url)
    if (held := folders.get(int(article.get("section_id") or 0))) is not None:
        row["folder"] = "/".join(p for p in held[1:] if p)
    return row


def _sorted(rows: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """Items and skipped articles of one page: `rows` pairs each item with its article."""
    items = [row for row, article in rows if article.get("user_segment_id") is None]
    skipped = [
        {"id": row["id"], "title": row["title"], "reason": LIMITED}
        for row, article in rows
        if article.get("user_segment_id") is not None
    ]
    return {"items": items, **({"skipped": skipped} if skipped else {})}


def _state(cursor: str | None) -> dict[str, Any]:
    if cursor is None or not cursor.startswith("{"):
        return {"pass": int(datetime.now(UTC).timestamp()), "l": 0, "c": 0, "after": None}
    try:
        st = cast(dict[str, Any], json.loads(cursor))
        st = {**st, "pass": int(st["pass"]), "l": int(st["l"]), "c": int(st["c"])}
    except (ValueError, KeyError, TypeError) as e:
        raise BadInput("The cursor is not one this plugin issued.") from e
    if "next" in st:
        raise BadInput("The cursor belongs to the other kind of pass.")
    return st


@tool(access="read")
def list_articles(
    ctx: Context, source: dict[str, Any], since: str | None = None, cursor: str | None = None
) -> dict[str, Any]:
    """The articles of the picked categories in the picked languages, one page of the site's a call. `since` is not
    used: the listing is whole."""
    del since
    categories, languages = _categories(source), _languages(ctx, source)
    st = _state(cursor)
    places: list[str | None] = [*categories] if categories else [None]
    if st["l"] >= len(languages) or st["c"] >= len(places):
        raise BadInput("The cursor is past the source's last category.")
    locale, category = languages[int(st["l"])], places[int(st["c"])]
    where = f"/categories/{category}" if category else ""
    params: dict[str, Any] = {"include": SIDELOADS, "page[size]": LIMIT}
    if st.get("after"):
        params["page[after]"] = str(st["after"])
    data = _get(ctx, f"{_base(ctx)}{API}/{locale}{where}/articles", "The article list", params)
    folders = _folders(data)
    rows = [
        (_row(a, locale, a, folders), a) for a in cast(list[dict[str, Any]], data.get("articles") or []) if not a.get("draft")
    ]
    meta = cast(dict[str, Any], data.get("meta") or {})
    if meta.get("has_more") and meta.get("after_cursor"):
        st["after"] = str(meta["after_cursor"])
    else:
        st["after"] = None
        st["c"] += 1
        if st["c"] >= len(places):
            st["c"], st["l"] = 0, st["l"] + 1
    out = _sorted(rows)
    if st["l"] >= len(languages):
        out["cursor"] = str(max(0, int(st["pass"]) - OVERLAP_S))
    else:
        out["next_cursor"] = json.dumps(st, separators=(",", ":"))
    return out


@tool(access="read")
def list_article_changes(ctx: Context, source: dict[str, Any], cursor: str | None = None) -> dict[str, Any]:
    """Articles of the picked categories and languages added or edited since `cursor` (a Unix time: a listing's or an
    earlier export's). An archived article is not in this export; the daily complete listing finds it."""
    categories, languages = set(_categories(source)), _languages(ctx, source)
    under = f"{API}/incremental/articles"
    if cursor is not None and cursor.startswith("{"):
        try:
            link = str(cast(dict[str, Any], json.loads(cursor))["next"])
        except (ValueError, KeyError, TypeError) as e:
            raise BadInput("The cursor is not one this plugin issued.") from e
        data = _get(ctx, _onward(ctx, link, under), "The changed articles")
    else:
        if cursor is not None and not cursor.isdigit():
            raise BadInput("The cursor is not one this plugin issued.")
        params = {"start_time": int(cursor or 0), "include": f"translations,{SIDELOADS}"}
        data = _get(ctx, f"{_base(ctx)}{under}", "The changed articles", params)
    folders = _folders(data)
    rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for a in cast(list[dict[str, Any]], data.get("articles") or []):
        held = folders.get(int(a.get("section_id") or 0))
        if categories and (held is None or held[0] not in categories):
            continue
        for t in cast(list[dict[str, Any]], a.get("translations") or []):
            locale = str(t.get("locale") or "").lower()
            if locale in languages and not t.get("draft") and not a.get("draft"):
                rows.append((_row(a, locale, {**t, "edited_at": t.get("updated_at")}, folders), a))
    out = _sorted(rows)
    if more := data.get("next_page"):
        out["next_cursor"] = json.dumps({"next": _onward(ctx, str(more), under)}, separators=(",", ":"))
    else:
        out["cursor"] = str(int(data.get("end_time") or cursor or 0))
    return out


def _is_text(mime: str) -> bool:
    return mime.startswith(TEXT_TYPES)


def _attachments(ctx: Context, article: str) -> list[dict[str, Any]]:
    data = _get(ctx, f"{_base(ctx)}{API}/articles/{article}/attachments", f"The attachments of article {article}")
    out: list[dict[str, Any]] = []
    for a in cast(list[dict[str, Any]], data.get("article_attachments") or []):
        if a.get("inline"):
            continue
        updated = str(a.get("updated_at") or _stamp(datetime.now(UTC)))
        out.append(
            {
                "id": f"att:{article}:{a['id']}",
                "title": str(a.get("file_name") or a["id"]),
                "updated_at": updated,
                "marker": f"{updated}:{a.get('size', '')}",
            }
        )
    return out


def _get_attachment(ctx: Context, article: str, attachment: str, tag: str | None) -> dict[str, Any]:
    what = f"Attachment {attachment}"
    data = _get(ctx, f"{_base(ctx)}{API}/articles/attachments/{attachment}", what)
    meta = cast(dict[str, Any], data.get("article_attachment") or {})
    if str(meta.get("article_id") or article) != article:
        raise NotFound(f"{what} is not on article {article}.")
    marker = f"{meta.get('updated_at') or ''}:{meta.get('size', '')}"
    if tag and tag == marker:
        return {"unchanged": True}
    if int(meta.get("size") or 0) > MAX_BYTES:
        raise TooLarge(f"{meta.get('file_name')} is larger than 25 MB.")
    link = str(meta.get("content_url") or "")
    if not link:
        raise NotFound(f"{what} has no download.")
    r = ctx.http.get(_onward(ctx, link, "/hc/article_attachments/"))
    if r.status_code in (404, 410):
        raise NotFound(f"The download answered {r.status_code}.")
    if r.status_code >= 400:
        raise _fail(r, "The download")
    title = str(meta.get("file_name") or attachment)
    mime = str(meta.get("content_type") or mimetypes.guess_type(title)[0] or "application/octet-stream")
    out: dict[str, Any] = {
        "id": f"att:{article}:{attachment}",
        "title": title,
        "mime": mime,
        "metadata": {"article": article},
        "marker": marker,
    }
    if _is_text(mime):
        out |= {"encoding": "text", "content": r.content.decode("utf-8-sig", errors="replace")}
    else:
        out |= {"encoding": "base64", "content": base64.b64encode(r.content).decode()}
    return out


@tool(access="read")
def get_article(ctx: Context, source: dict[str, Any], id: str, tag: str | None = None) -> dict[str, Any]:
    """One article in one language as HTML, with its attachments as children when the source takes them in; or one
    attachment. `{"unchanged": true}` when `tag` is still the item's marker. An article that is gone, archived, a
    draft or limited to a user segment is NOT_FOUND."""
    if m := ATTACHMENT_ID.match(id):
        return _get_attachment(ctx, m.group(1), m.group(2), tag)
    m = ITEM_ID.match(id)
    if m is None:
        raise BadInput(f"{id[:40]!r} is not an article id.")
    number, locale = m.group(1), m.group(2).lower()
    what = f"Article {number}"
    data = _get(ctx, f"{_base(ctx)}{API}/{locale}/articles/{number}", what, {"include": SIDELOADS})
    article = cast(dict[str, Any], data.get("article") or {})
    if article.get("user_segment_id") is not None:
        raise NotFound(LIMITED)
    if article.get("draft"):
        raise NotFound(f"{what} is a draft.")
    folders = _folders(data)
    row = _row(article, locale, article, folders)
    if tag and tag == row["marker"]:
        return {"unchanged": True}
    held = folders.get(int(article.get("section_id") or 0))
    out: dict[str, Any] = {
        "id": row["id"],
        "title": row["title"],
        "mime": "text/html",
        "encoding": "text",
        "content": str(article.get("body") or ""),
        "metadata": {
            "category": held[1] if held else None,
            "section": held[2] if held else None,
            "locale": locale,
        },
        # Everyone may read it: an article limited to a user segment is never taken in.
        "allowed": [],
        "marker": row["marker"],
    }
    for key in ("url", "folder"):
        if key in row:
            out[key] = row[key]
    if source.get("attachments") is True:
        out["children"] = _attachments(ctx, number)
    return out


@tool(access="read")
def list_categories(
    ctx: Context,
    source: dict[str, Any] | None = None,
    query: str | None = None,
    parent: str | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """The help centre's categories whose name contains `query`, one page of the site's a call. A category has no
    children to pick, so a parent answers nothing."""
    del source
    if parent:
        return {"scopes": []}
    params: dict[str, Any] = {"page[size]": LIMIT}
    if cursor:
        params["page[after]"] = cursor
    data = _get(ctx, f"{_base(ctx)}{API}/categories", "The category list", params)
    text = (query or "").strip().lower()
    scopes = [
        {"id": str(c["id"]), "title": str(c.get("name") or c["id"]), "kind": "category"}
        for c in cast(list[dict[str, Any]], data.get("categories") or [])
        if text in str(c.get("name") or "").lower()
    ]
    out: dict[str, Any] = {"scopes": scopes}
    meta = cast(dict[str, Any], data.get("meta") or {})
    if meta.get("has_more") and meta.get("after_cursor"):
        out["next_cursor"] = str(meta["after_cursor"])
    return out
