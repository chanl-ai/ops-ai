"""The fake apps a dev stack runs for knowledge sources, on their server in process: the sample space each app starts
with, a call that does not carry the credential the fake issued, and what each control action changes in what the app
answers next."""

from __future__ import annotations

import importlib
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
systems: Any = importlib.import_module("fake_apps.systems")
sample: Any = importlib.import_module("fake_apps.sample")
served: Any = importlib.import_module("fake_apps.__main__")

TOKEN = "issued-by-the-fake-sign-in"


class SignIn:
    """Microsoft's sign-in with one token issued."""

    def __init__(self) -> None:
        self.secret_apps: dict[str, str] = {}
        self.token_requests: list[dict[str, Any]] = []
        self.issued = {TOKEN}

    def authorize(self, query: dict[str, str], who: str) -> str:
        return query.get("redirect_uri", "")

    def token(self, system: str, form: dict[str, str], authorization: str = "") -> tuple[int, dict[str, Any]]:
        return 400, {"error": "invalid_grant"}

    def whose(self, authorization: str) -> str | None:
        return "it.admin@contoso.test" if authorization.removeprefix("Bearer ") in self.issued else None

    def sign_out(self) -> None:
        self.issued.clear()


class Apps:
    def __init__(self) -> None:
        self.running = systems.systems(SignIn(), address="10.0.0.7", ca_file=Path("unused.crt"))
        self.client = TestClient(self.running.app())

    def wiki(self, path: str, **params: str) -> Any:
        token = self.running.confluence_token
        auth = systems.basic(systems.CONFLUENCE_USER, token)
        return self.client.get(
            f"/wiki{path}", params=params, headers={"Host": systems.CONFLUENCE_HOST, "Authorization": auth}
        )

    def graph(self, path: str, token: str = TOKEN) -> Any:
        return self.client.get(f"/v1.0{path}", headers={"Host": systems.GRAPH_HOST, "Authorization": f"Bearer {token}"})

    def wiki_titles(self, space: str) -> list[str]:
        titles: list[str] = []
        start = 0
        while True:
            page = self.wiki("/rest/api/content", spaceKey=space, start=str(start)).json()
            titles += [r["title"] for r in page["results"]]
            if "next" not in page["_links"]:
                return titles
            start += len(page["results"])

    def files(self, drive: str) -> list[str]:
        names: list[str] = []
        link = f"/drives/{drive}/root/delta"
        while True:
            page = self.graph(link).json()
            names += [r["name"] for r in page["value"] if "file" in r]
            if "@odata.nextLink" not in page:
                return names
            link = page["@odata.nextLink"].removeprefix("https://graph.microsoft.com/v1.0")


def test_each_app_starts_with_the_same_two_areas_and_eight_pages() -> None:
    apps = Apps()
    spaces = {s["name"]: s["key"] for s in apps.wiki("/rest/api/space").json()["results"]}
    in_wiki = {area: sorted(apps.wiki_titles(key)) for area, key in spaces.items()}
    in_sharepoint = {
        area: sorted(n.removesuffix(".md") for n in apps.files(drive) if n.endswith(".md"))
        for area, (_, _, drive) in sample.SITES.items()
    }
    expected = {area: sorted(p.title for p in sample.PAGES if p.area == area) for area in (sample.LOAN, sample.STORE)}
    assert in_wiki == expected
    assert in_sharepoint == expected
    assert sum(len(titles) for titles in expected.values()) == 8
    attached = apps.wiki("/rest/api/content/1101/child/attachment").json()["results"]
    assert [a["title"] for a in attached] == [sample.ATTACHMENT]
    assert sample.ATTACHMENT in apps.files(sample.SITES[sample.LOAN][2])


def test_a_call_without_the_credential_the_fake_issued_is_refused_and_so_is_one_after_sign_out() -> None:
    apps = Apps()
    assert apps.graph("/sites/root", token="made-up").status_code == 401
    assert apps.graph("/sites/root").status_code == 200
    before = apps.wiki("/rest/api/space")
    apps.running.control("sharepoint", "sign-out")
    apps.running.control("confluence", "sign-out")
    old = {"Host": systems.CONFLUENCE_HOST, "Authorization": before.request.headers["Authorization"]}
    assert before.status_code == 200
    assert apps.graph("/sites/root").status_code == 401
    assert apps.client.get("/wiki/rest/api/space", headers=old).status_code == 401
    assert apps.wiki("/rest/api/space").status_code == 200
    assert len(apps.running.refused) == 3


def test_each_control_action_changes_what_the_app_answers_next() -> None:
    apps = Apps()
    fees = "/rest/api/content/1101"
    assert sample.FEE_BEFORE in apps.wiki(fees, expand="body.export_view").json()["body"]["export_view"]["value"]

    apps.running.control("confluence", "edit")
    edited = apps.wiki(fees, expand="body.export_view,version").json()
    assert sample.FEE_AFTER in edited["body"]["export_view"]["value"] and edited["version"]["number"] == 2

    apps.running.control("confluence", "delete")
    apps.running.control("sharepoint", "delete")
    assert sample.KING_STREET not in apps.wiki_titles("STORE")
    assert f"{sample.KING_STREET}.md" not in apps.files(sample.SITES[sample.STORE][2])

    apps.running.control("confluence", "restrict")
    read = apps.wiki(fees, expand="restrictions.read.restrictions.group,version").json()
    assert [g["name"] for g in read["restrictions"]["read"]["restrictions"]["group"]["results"]] == [sample.READERS]
    assert read["version"]["number"] == 2

    apps.running.control("confluence", "slow-down")
    slowed = apps.wiki("/rest/api/space")
    assert (slowed.status_code, slowed.headers["Retry-After"]) == (429, str(systems.SLOW_DOWN_S))
    assert apps.wiki("/rest/api/space").status_code == 200

    apps.running.control("confluence", "fail", "Travel expenses")
    assert apps.wiki("/rest/api/content/1202").status_code == 500
    assert apps.wiki("/rest/api/content/1201").status_code == 200

    apps.running.control("confluence", "reset")
    assert apps.wiki("/rest/api/content/1202").status_code == 200
    assert sample.FEE_BEFORE in apps.wiki(fees, expand="body.export_view").json()["body"]["export_view"]["value"]
    assert sample.KING_STREET in apps.wiki_titles("STORE")


def test_the_sign_in_browser_talks_only_to_the_server_whose_certificate_it_was_given(tmp_path: Path) -> None:
    folders = [tmp_path / "apps", tmp_path / "other"]
    for folder in folders:
        folder.mkdir()
    (cert, key), (other, _) = (served.certificate(folder) for folder in folders)
    running = systems.systems(SignIn(), address="127.0.0.1", ca_file=cert)
    server = uvicorn.Server(
        uvicorn.Config(
            running.app(), host="127.0.0.1", port=0, ssl_certfile=str(cert), ssl_keyfile=str(key), log_level="error"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        until = time.monotonic() + 20
        while not server.started and time.monotonic() < until:
            time.sleep(0.02)
        running.port = server.servers[0].sockets[0].getsockname()[1]
        back = "https%3A%2F%2Fconsole.harborpine.test%2Fback%3Fcode%3Dc1%26state%3Ds1"
        asked = f"https://{systems.LOGIN_HOST}/contoso/oauth2/v2.0/authorize?redirect_uri={back}"
        assert running.sign_in(asked) == {"code": "c1", "state": "s1"}
        running.ca_file = other
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            running.sign_in(asked)
    finally:
        server.should_exit = True
        thread.join(timeout=20)
