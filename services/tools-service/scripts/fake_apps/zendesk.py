"""A small Zendesk help centre, answering in the shapes of the Help Center API: its locales, categories, articles
listed by locale and by category with cursor paging (`page[size]`, `page[after]`, `meta` and `links`), one article in
one locale, the incremental article export (`start_time`, `end_time`, `next_page`), an article's attachments and a
download. `include` sideloads sections and categories, and translations on the incremental export.

An article limited to a user segment carries `user_segment_id`; an archived one is listed nowhere and answers 404. The
incremental export allows 10 calls a minute, as Zendesk's incremental exports do, and answers 429 with Retry-After
past that. A new one holds no category and no article: `sample.load_zendesk` or a use case fills it. Ids and names are
the fake's; no site was involved."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode

import httpx

LONG_AGO = datetime.now(UTC) - timedelta(days=10)
API = "/api/v2/help_center"
# Calls to the incremental export allowed inside WINDOW_S seconds.
EXPORTS = 10
WINDOW_S = 60


def iso(when: datetime) -> str:
    return f"{when.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


@dataclass
class Translation:
    title: str
    body: str
    when: datetime = LONG_AGO


@dataclass
class Attachment:
    id: int
    file_name: str
    content: bytes
    content_type: str
    when: datetime = LONG_AGO


@dataclass
class Article:
    id: int
    section: int
    source_locale: str
    translations: dict[str, Translation]
    segment: int | None = None
    archived: bool = False
    attachments: list[Attachment] = field(default_factory=list[Attachment])

    @property
    def title(self) -> str:
        return self.translations[self.source_locale].title

    @property
    def when(self) -> datetime:
        return max(t.when for t in self.translations.values())


class FakeZendesk:
    def __init__(
        self, host: str = "acme.zendesk.test", page_size: int = 2, now: Callable[[], datetime] | None = None
    ) -> None:
        self.host, self.page_size = host, page_size
        self.now: Callable[[], datetime] = now or (lambda: datetime.now(UTC))
        self.locales: list[str] = ["en-us"]
        self.categories: dict[int, str] = {}
        self.sections: dict[int, tuple[int, str]] = {}
        self.articles: dict[int, Article] = {}
        self.requests: list[httpx.Request] = []
        self._exports: list[datetime] = []

    def add_category(self, category_id: int, name: str) -> int:
        self.categories[category_id] = name
        return category_id

    def add_section(self, section_id: int, category_id: int, name: str) -> int:
        self.sections[section_id] = (category_id, name)
        return section_id

    def add(  # noqa: PLR0917  (the article as one line of a sample, as FakeConfluence.add takes a page)
        self, article_id: int, section_id: int, title: str, body: str, locale: str = "en-us", segment: int | None = None
    ) -> Article:
        if locale not in self.locales:
            self.locales.append(locale)
        self.articles[article_id] = Article(article_id, section_id, locale, {locale: Translation(title, body)}, segment)
        return self.articles[article_id]

    def translate(self, article_id: int, locale: str, title: str, body: str) -> int:
        if locale not in self.locales:
            self.locales.append(locale)
        self.articles[article_id].translations[locale] = Translation(title, body)
        return article_id

    def edit(self, article_id: int, body: str, when: datetime | None = None, locale: str | None = None) -> int:
        a = self.articles[article_id]
        t = a.translations[locale or a.source_locale]
        t.body, t.when = body, when or self.now()
        return article_id

    def remove(self, article_id: int) -> int:
        """Archives the article, as deleting one does: it is listed nowhere and answers 404."""
        self.articles[article_id].archived = True
        return article_id

    def attach(self, article_id: int, attachment_id: int, file_name: str, content: bytes, content_type: str) -> int:
        self.articles[article_id].attachments.append(Attachment(attachment_id, file_name, content, content_type))
        return attachment_id

    def restrict(self, article_id: int, segment_id: int) -> int:
        """Only `segment_id` may read the article. Its `updated_at` does not move."""
        self.articles[article_id].segment = segment_id
        return article_id

    def find(self, named: str) -> Article | None:
        """An article by its id or its title."""
        if named.isdigit() and int(named) in self.articles:
            return self.articles[int(named)]
        return next((a for a in self.articles.values() if a.title.lower() == named.lower()), None)

    @property
    def site_url(self) -> str:
        return f"https://{self.host}"

    def article_json(self, a: Article, locale: str, *, translations: bool = False) -> dict[str, Any]:
        t = a.translations[locale]
        out: dict[str, Any] = {
            "id": a.id,
            "title": t.title,
            "body": t.body,
            "locale": locale,
            "source_locale": a.source_locale,
            "html_url": f"{self.site_url}/hc/{locale}/articles/{a.id}",
            "section_id": a.section,
            "user_segment_id": a.segment,
            "draft": False,
            "updated_at": iso(a.when),
            "edited_at": iso(t.when),
            "label_names": [],
        }
        if translations:
            out["translations"] = [
                {
                    "locale": code,
                    "title": each.title,
                    "body": each.body,
                    "updated_at": iso(each.when),
                    "draft": False,
                    "html_url": f"{self.site_url}/hc/{code}/articles/{a.id}",
                }
                for code, each in a.translations.items()
            ]
        return out

    def attachment_json(self, a: Article, att: Attachment) -> dict[str, Any]:
        return {
            "id": att.id,
            "article_id": a.id,
            "file_name": att.file_name,
            "content_url": f"{self.site_url}/hc/article_attachments/{att.id}/{att.file_name}",
            "content_type": att.content_type,
            "size": len(att.content),
            "inline": False,
            "updated_at": iso(att.when),
        }

    def _sideloads(self, rows: list[Article], include: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        sections = sorted({a.section for a in rows})
        if "sections" in include:
            out["sections"] = [
                {"id": s, "category_id": self.sections[s][0], "name": self.sections[s][1]} for s in sections
            ]
        if "categories" in include:
            ids = sorted({self.sections[s][0] for s in sections})
            out["categories"] = [{"id": c, "name": self.categories[c]} for c in ids]
        return out

    def _paged(self, key: str, rows: list[dict[str, Any]], url: httpx.URL, q: dict[str, str]) -> dict[str, Any]:
        size = max(1, min(int(q.get("page[size]") or self.page_size), self.page_size))
        start = int(q.get("page[after]") or 0)
        window = rows[start : start + size]
        more = start + size < len(rows)
        after = str(start + size) if more else None
        onward = {**{k: v for k, v in q.items() if k != "page[after]"}, "page[after]": after or ""}
        return {
            key: window,
            "meta": {"has_more": more, "after_cursor": after},
            "links": {"next": f"{self.site_url}{url.path}?{urlencode(onward)}" if more else None},
        }

    def _listed(self, locale: str, category: int | None) -> list[Article]:
        return [
            a
            for a in self.articles.values()
            if not a.archived
            and locale in a.translations
            and (category is None or self.sections[a.section][0] == category)
        ]

    def _export(self, q: dict[str, str]) -> httpx.Response:
        now = self.now()
        self._exports = [t for t in self._exports if (now - t).total_seconds() < WINDOW_S]
        if len(self._exports) >= EXPORTS:
            wait = math.ceil(WINDOW_S - (now - self._exports[0]).total_seconds())
            return httpx.Response(429, json={"error": "TooManyRequests"}, headers={"Retry-After": str(max(1, wait))})
        self._exports.append(now)
        start = int(q.get("start_time") or 0)
        include = q.get("include", "")
        hits = sorted(
            (a for a in self.articles.values() if not a.archived and int(a.when.timestamp()) > start),
            key=lambda a: a.when,
        )
        # Pages of one export are counted from its start time, so articles changed in the same second are not lost;
        # the last page's end time is where the next export starts.
        at = int(q.get("page") or 0)
        window = hits[at : at + self.page_size]
        more = at + self.page_size < len(hits)
        end = start if more or not window else int(window[-1].when.timestamp())
        onward = None
        if more:
            turned = urlencode({**q, "page": str(at + self.page_size)})
            onward = f"{self.site_url}{API}/incremental/articles?{turned}"
        rows = [self.article_json(a, a.source_locale, translations="translations" in include) for a in window]
        return httpx.Response(
            200,
            json={
                "articles": rows,
                "count": len(rows),
                "end_time": end,
                "next_page": onward,
                **self._sideloads(window, include),
            },
        )

    def _attachment(self, attachment_id: int) -> tuple[Article, Attachment] | None:
        for a in self.articles.values():
            for att in a.attachments:
                if att.id == attachment_id and not a.archived:
                    return a, att
        return None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        assert url.host == self.host, url.host
        path = unquote(url.path)
        q = {k: v[0] for k, v in parse_qs(url.query.decode()).items()}
        include = q.get("include", "")
        missing = httpx.Response(404, json={"error": "RecordNotFound"})
        if m := re.fullmatch(r"/hc/article_attachments/(\d+)/.+", path):
            held = self._attachment(int(m.group(1)))
            return httpx.Response(200, content=held[1].content) if held else missing
        if not path.startswith(API):
            return missing
        route = path.removeprefix(API)
        if route == "/locales":
            return httpx.Response(200, json={"locales": self.locales, "default_locale": self.locales[0]})
        if route == "/categories":
            rows = [
                {
                    "id": c,
                    "name": name,
                    "locale": self.locales[0],
                    "html_url": f"{self.site_url}/hc/{self.locales[0]}/categories/{c}",
                    "updated_at": iso(LONG_AGO),
                }
                for c, name in self.categories.items()
            ]
            return httpx.Response(200, json=self._paged("categories", rows, url, q))
        if route == "/incremental/articles":
            return self._export(q)
        if m := re.fullmatch(r"/articles/(\d+)/attachments", route):
            a = self.articles.get(int(m.group(1)))
            if a is None or a.archived:
                return missing
            return httpx.Response(
                200, json={"article_attachments": [self.attachment_json(a, x) for x in a.attachments]}
            )
        if m := re.fullmatch(r"/articles/attachments/(\d+)", route):
            held = self._attachment(int(m.group(1)))
            return httpx.Response(200, json={"article_attachment": self.attachment_json(*held)}) if held else missing
        if m := re.fullmatch(r"/([A-Za-z-]+)(?:/categories/(\d+))?/articles", route):
            locale, category = m.group(1).lower(), int(m.group(2)) if m.group(2) else None
            if category is not None and category not in self.categories:
                return missing
            found = self._listed(locale, category)
            page = self._paged("articles", [self.article_json(a, locale) for a in found], url, q)
            shown = {row["id"] for row in page["articles"]}
            return httpx.Response(200, json={**page, **self._sideloads([a for a in found if a.id in shown], include)})
        if m := re.fullmatch(r"/([A-Za-z-]+)/articles/(\d+)", route):
            locale, a = m.group(1).lower(), self.articles.get(int(m.group(2)))
            if a is None or a.archived or locale not in a.translations:
                return missing
            return httpx.Response(200, json={"article": self.article_json(a, locale), **self._sideloads([a], include)})
        return missing

    def bodies(self) -> list[httpx.Request]:
        """Each request that read one article whole."""
        return [r for r in self.requests if re.fullmatch(rf"{API}/[A-Za-z-]+/articles/\d+", unquote(r.url.path))]
