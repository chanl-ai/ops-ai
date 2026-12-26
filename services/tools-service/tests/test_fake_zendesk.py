"""The fake Zendesk help centre a dev stack runs for knowledge sources, on the fake apps' server in process: the sample
it starts with, a call that does not carry a token its sign-in issued, what each control action changes in what it
answers next, an article in two languages, and the limit on how often its list of changes may be asked."""

from __future__ import annotations

import importlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
systems: Any = importlib.import_module("fake_apps.systems")
sample: Any = importlib.import_module("fake_apps.sample")
zendesk: Any = importlib.import_module("fake_apps.zendesk")

TOKEN = "issued-by-the-fake-sign-in"
HELP = "/api/v2/help_center"
SITE = "https://acme.zendesk.test"
FRENCH = ("Frais 2026", "<h1>Frais 2026</h1><p>Les frais de retard sont de 25 dollars.</p>")


class SignIn:
    """A sign-in with one token issued, keeping what its token route was asked."""

    def __init__(self) -> None:
        self.secret_apps: dict[str, str] = {}
        self.token_requests: list[dict[str, Any]] = []
        self.issued = {TOKEN}

    def authorize(self, query: dict[str, str], who: str) -> str:
        return query.get("redirect_uri", "") + "?code=made-up"

    def token(self, system: str, form: dict[str, str], authorization: str = "") -> tuple[int, dict[str, Any]]:
        self.token_requests.append({"system": system, **form})
        return 400, {"error": "invalid_grant"}

    def whose(self, authorization: str) -> str | None:
        return "it.admin@contoso.test" if authorization.removeprefix("Bearer ") in self.issued else None

    def sign_out(self) -> None:
        self.issued.clear()


class Apps:
    def __init__(self, help_login: SignIn | None = None) -> None:
        self.login = SignIn()
        if help_login is None:
            self.running = systems.systems(self.login, address="10.0.0.7", ca_file=Path("unused.crt"))
        else:
            self.running = systems.systems(
                self.login, address="10.0.0.7", ca_file=Path("unused.crt"), help_login=help_login
            )
        self.client = TestClient(self.running.app(), follow_redirects=False)

    def get(self, path: str, token: str = TOKEN, **params: str) -> Any:
        """One call to the help centre's host; `path` may carry its own query."""
        headers = {"Host": systems.ZENDESK_HOST, "Authorization": f"Bearer {token}"}
        return self.client.get(path, params=params or None, headers=headers)

    def pages(self, path: str, key: str, **params: str) -> list[list[dict[str, Any]]]:
        """Every page of a list route, following the cursor each page names."""
        out: list[list[dict[str, Any]]] = []
        after: str | None = None
        while len(out) < 20:
            more = {"page[after]": after} if after else {}
            page = self.get(f"{HELP}{path}", **params, **more).json()
            out.append(page[key])
            if not page["meta"]["has_more"]:
                assert page["links"]["next"] is None
                return out
            after = page["meta"]["after_cursor"]
        raise AssertionError(f"{path} never reached its last page")

    def titles(self, locale: str = "en-us") -> list[str]:
        return [a["title"] for page in self.pages(f"/{locale}/articles", "articles") for a in page]

    def article(self, article_id: int, locale: str = "en-us") -> Any:
        return self.get(f"{HELP}/{locale}/articles/{article_id}")

    def changed(self, since: int) -> tuple[list[int], int]:
        """The ids of the articles changed after `since`, oldest first, and the time the next pass starts from."""
        ids: list[int] = []
        link = f"{HELP}/incremental/articles?start_time={since}"
        for _ in range(8):
            page = self.get(link).json()
            ids += [a["id"] for a in page["articles"]]
            if not page["next_page"]:
                return ids, page["end_time"]
            nxt = urlsplit(str(page["next_page"]))
            link = f"{nxt.path}?{nxt.query}"
        raise AssertionError("the list of changes never reached its last page")


class Clock:
    """The time the fake reads, moved by the test."""

    def __init__(self) -> None:
        self.at = datetime(2026, 3, 2, 9, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.at

    def forward(self, seconds: int) -> None:
        self.at += timedelta(seconds=seconds)


def test_the_help_centre_starts_with_the_same_two_areas_and_eight_pages() -> None:
    apps = Apps()
    categories = {c["name"]: c["id"] for page in apps.pages("/categories", "categories") for c in page}
    assert categories == {sample.LOAN: 501, sample.STORE: 502}

    listed = apps.pages("/en-us/articles", "articles")
    assert [len(page) for page in listed] == [2, 2, 2, 2]
    articles = {a["id"]: a for page in listed for a in page}
    assert {i: a["title"] for i, a in articles.items()} == {int(p.id): p.title for p in sample.PAGES}
    assert articles[1101]["body"] == sample.html(sample.by_title(sample.FEES))
    assert articles[1101]["html_url"] == f"{SITE}/hc/en-us/articles/1101"
    assert datetime.strptime(articles[1101]["updated_at"], "%Y-%m-%dT%H:%M:%SZ")
    limited = {a["title"]: a["user_segment_id"] for a in articles.values() if a["user_segment_id"] is not None}
    assert limited == {sample.RESTRICTED: 7001}

    loans = apps.get(f"{HELP}/en-us/categories/501/articles", include="sections,categories").json()
    assert [c["name"] for c in loans["categories"]] == [sample.LOAN]
    folders = {s["id"]: s["name"] for s in loans["sections"]}
    assert {folders[a["section_id"]] for a in loans["articles"]} <= {"Fees", "Travel"}
    in_loans = [a["title"] for page in apps.pages("/en-us/categories/501/articles", "articles") for a in page]
    assert sorted(in_loans) == sorted(p.title for p in sample.PAGES if p.area == sample.LOAN)

    attached = apps.get(f"{HELP}/articles/1101/attachments").json()["article_attachments"]
    assert [(a["id"], a["file_name"], a["content_type"]) for a in attached] == [
        (9001, sample.ATTACHMENT, "application/pdf")
    ]
    one = apps.get(f"{HELP}/articles/attachments/9001").json()["article_attachment"]
    assert one["content_url"] == attached[0]["content_url"]
    served = urlsplit(str(one["content_url"]))
    assert (served.scheme, served.hostname) == ("https", systems.ZENDESK_HOST)
    assert apps.get(served.path).content == sample.pdf(sample.ATTACHMENT_SAYS)


def test_a_call_without_a_token_the_sign_in_issued_is_refused_and_so_is_one_after_sign_out() -> None:
    apps = Apps()
    locales = f"{HELP}/locales"
    assert apps.get(locales, token="made-up").status_code == 401
    assert apps.get(locales).json() == {"locales": ["en-us"], "default_locale": "en-us"}
    apps.running.control("zendesk", "sign-out")
    assert apps.get(locales).status_code == 401
    assert apps.running.refused == [f"{systems.ZENDESK_HOST}{locales}"] * 2
    assert {app for app, _, _ in apps.running.asked} == {"zendesk"}


def test_signing_in_to_the_help_centre_needs_no_token_and_uses_the_help_centres_own_sign_in() -> None:
    help_login = SignIn()
    help_login.issued = {"issued-by-the-help-centre"}
    apps = Apps(help_login)
    host = {"Host": systems.ZENDESK_HOST}
    back = "https://console.test/callback"

    sent = apps.client.get("/oauth/authorizations/new", params={"redirect_uri": back, "state": "s1"}, headers=host)
    assert (sent.status_code, sent.headers["Location"]) == (302, f"{back}?code=made-up")
    asked = apps.client.post("/oauth/tokens", data={"grant_type": "authorization_code", "code": "c1"}, headers=host)
    assert (asked.status_code, asked.json()) == (400, {"error": "invalid_grant"})
    assert help_login.token_requests == [{"system": "zendesk", "grant_type": "authorization_code", "code": "c1"}]
    assert apps.running.refused == []

    secret = apps.running.zendesk_client_secret
    assert secret and help_login.secret_apps == {systems.ZENDESK_CLIENT_ID: secret}
    assert apps.running.info()["zendesk"] == {
        "siteUrl": SITE,
        "clientId": systems.ZENDESK_CLIENT_ID,
        "clientSecret": secret,
    }
    assert apps.running.zendesk_client_id == systems.ZENDESK_CLIENT_ID
    assert apps.get(f"{HELP}/locales", token="issued-by-the-help-centre").status_code == 200
    assert apps.get(f"{HELP}/locales", token=TOKEN).status_code == 401


def test_each_control_action_changes_what_the_help_centre_answers_next() -> None:
    apps = Apps()
    fees = apps.running.zendesk.find(sample.FEES).id
    assert (fees, apps.running.zendesk.find("fees 2026").title) == (1101, sample.FEES)
    assert sample.FEE_BEFORE in apps.article(fees).json()["article"]["body"]
    everything, before = apps.changed(0)
    assert sorted(everything) == sorted(int(p.id) for p in sample.PAGES)
    assert apps.changed(before) == ([], before)

    apps.running.control("zendesk", "edit")
    edited = apps.article(fees).json()["article"]
    assert sample.FEE_AFTER in edited["body"]
    changed, after = apps.changed(before)
    assert changed == [fees] and after > before

    apps.running.control("zendesk", "delete")
    assert sample.KING_STREET not in apps.titles()
    assert apps.article(2101).status_code == 404
    assert apps.article(2101).json() == {"error": "RecordNotFound"}
    assert apps.changed(after)[0] == []

    assert edited["user_segment_id"] is None
    apps.running.control("zendesk", "restrict")
    limited = apps.article(fees).json()["article"]
    assert isinstance(limited["user_segment_id"], int)
    assert limited["updated_at"] == edited["updated_at"]

    apps.running.control("zendesk", "slow-down")
    slowed = apps.get(f"{HELP}/locales")
    assert (slowed.status_code, slowed.headers["Retry-After"]) == (429, str(systems.SLOW_DOWN_S))
    assert apps.get(f"{HELP}/locales").status_code == 200

    apps.running.control("zendesk", "fail", "Travel expenses")
    assert apps.article(1202).status_code == 500
    assert apps.article(1201).status_code == 200
    assert "Travel expenses" in apps.titles()
    with pytest.raises(systems.Refused):
        apps.running.control("zendesk", "edit", "A page nobody wrote")

    apps.running.control("zendesk", "reset")
    assert apps.article(1202).status_code == 200
    back = apps.article(fees).json()["article"]
    assert sample.FEE_BEFORE in back["body"] and back["user_segment_id"] is None
    assert sample.KING_STREET in apps.titles()


def test_an_article_in_two_languages_is_listed_under_each_with_that_languages_words() -> None:
    fake = zendesk.FakeZendesk()
    sample.load_zendesk(fake)
    fake.translate(1101, "fr", *FRENCH)
    with httpx.Client(transport=httpx.MockTransport(fake), base_url=fake.site_url) as site:
        assert site.get(f"{HELP}/locales").json() == {"locales": ["en-us", "fr"], "default_locale": "en-us"}
        in_french = site.get(f"{HELP}/fr/articles").json()
        assert in_french["meta"]["has_more"] is False
        assert [
            (a["id"], a["title"], a["body"], a["locale"], a["source_locale"], a["html_url"])
            for a in in_french["articles"]
        ] == [(1101, *FRENCH, "fr", "en-us", f"{SITE}/hc/fr/articles/1101")]
        in_english = site.get(f"{HELP}/en-us/articles/1101").json()["article"]
        assert (in_english["title"], in_english["locale"]) == (sample.FEES, "en-us")
        assert site.get(f"{HELP}/fr/articles/1101").json()["article"]["title"] == FRENCH[0]
        missing = site.get(f"{HELP}/fr/articles/1102")
        assert (missing.status_code, missing.json()) == (404, {"error": "RecordNotFound"})

        changes = site.get(f"{HELP}/incremental/articles", params={"start_time": "0", "include": "translations"})
        told = {a["id"]: {t["locale"]: t["title"] for t in a["translations"]} for a in changes.json()["articles"]}
        assert told[1101] == {"en-us": sample.FEES, "fr": FRENCH[0]}
        assert told[1102] == {"en-us": "Fees 2025"}


def test_the_eleventh_ask_for_changes_inside_a_minute_is_told_how_long_to_wait() -> None:
    clock = Clock()
    fake = zendesk.FakeZendesk(now=clock)
    with httpx.Client(transport=httpx.MockTransport(fake), base_url=fake.site_url) as site:
        changes = f"{HELP}/incremental/articles?start_time=0"
        assert [site.get(changes).status_code for _ in range(10)] == [200] * 10
        clock.forward(10)
        refused = site.get(changes)
        assert (refused.status_code, refused.headers["Retry-After"]) == (429, "50")
        assert site.get(f"{HELP}/locales").status_code == 200
        clock.forward(51)
        answered = site.get(changes)
        assert (answered.status_code, answered.json()["articles"]) == (200, [])
