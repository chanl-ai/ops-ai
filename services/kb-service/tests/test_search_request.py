"""What a caller sends with a search or a query, by failure mode: a filter or a stricter floor accepted and not
applied; a looser floor widening the results below the base's own; a field nothing reads accepted in silence, so
a caller believes it narrowed what it got; and the further bases a query names accepted and never searched."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from .test_bases_and_sources import data
from .test_search_filters import base, client, pushed  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture

QUESTION = "repayment charge on a loan"
EVERY_TERM = "An early repayment charge applies to this loan."
HALF_THE_TERMS = "A charge on each loan is reviewed every year."


def only(key: str, value: str) -> dict[str, Any]:
    return {"match": "all", "conditions": [{"key": key, "op": "is", "value": value}]}


async def found(http: httpx.AsyncClient, kb: str, **extra: Any) -> set[str]:
    body = {"kbIds": [kb], "question": QUESTION, **extra}
    return {p["title"] for p in data(await http.post("/v1/knowledge-bases/search", json=body))["passages"]}


async def test_a_filter_the_caller_sends_narrows_search_and_query(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    kb = await base(client, "Fees", {"searchMode": "keyword"})
    for name, product in (("Gold fees", "gold"), ("Basic fees", "basic")):
        mapping = [{"key": "product", "from": f"static:{product}"}]
        await pushed(client, [kb], name, EVERY_TERM, collection=name, metadataMapping=mapping)
    assert await found(client, kb, filters=only("product", "gold")) == {"Gold fees"}
    assert await found(client, kb, filters=only("product", "platinum")) == set()
    body = {"question": QUESTION, "filters": only("product", "gold")}
    answered = data(await client.post(f"/v1/knowledge-bases/{kb}/query", json=body))
    assert {c["documentTitle"] for c in answered["chunks"]} == {"Gold fees"}, answered["chunks"]


@pytest.mark.parametrize(("mode", "floor"), [("keyword", "threshold"), ("meaning", "meaningThreshold")])
async def test_a_stricter_floor_the_caller_sends_drops_the_weaker_piece(
    client: httpx.AsyncClient,  # noqa: F811
    mode: str,
    floor: str,
) -> None:
    kb = await base(client, "Fees", {"searchMode": mode, "threshold": 0.1, "meaningThreshold": 0.0})
    await pushed(client, [kb], "Charge", EVERY_TERM, collection="a")
    await pushed(client, [kb], "Review", HALF_THE_TERMS, collection="b")
    assert await found(client, kb) == {"Charge", "Review"}, "both pieces pass the base's own floor"
    body = {"kbIds": [kb], "question": QUESTION}
    scores = {
        p["title"]: p["lanes"][mode]
        for p in data(await client.post("/v1/knowledge-bases/search", json=body))["passages"]
    }
    assert scores["Charge"] > scores["Review"], scores
    assert await found(client, kb, **{floor: (scores["Charge"] + scores["Review"]) / 2}) == {"Charge"}


async def test_a_query_returns_at_most_the_limit_it_asks_for_and_never_more_than_the_base(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    kb = await base(client, "Fees", {"searchMode": "keyword", "threshold": 0.1, "rerank": False, "chunkLimit": 2})
    for name in ("North", "South", "East"):
        await pushed(client, [kb], name, f"{EVERY_TERM} It is set by the {name} desk.", collection=name)

    async def returned(**extra: Any) -> int:
        body = {"question": QUESTION, **extra}
        return len(data(await client.post(f"/v1/knowledge-bases/{kb}/query", json=body))["chunks"])

    assert (await returned(), await returned(limit=1), await returned(limit=20)) == (2, 1, 2)


async def test_a_looser_floor_than_the_bases_own_widens_nothing(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    kb = await base(client, "Fees", {"searchMode": "keyword", "threshold": 0.9})
    await pushed(client, [kb], "Charge", EVERY_TERM, collection="a")
    await pushed(client, [kb], "Review", HALF_THE_TERMS, collection="b")
    assert await found(client, kb, threshold=0.1) == {"Charge"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("settings", {"threshold": 0.9}),
        ("overrides", {"limit": 1}),
        ("runtime", {"a": 1}),
        ("runAsId", "usr_maya"),
    ],
)
async def test_a_field_nothing_reads_is_refused_by_name(
    client: httpx.AsyncClient,  # noqa: F811
    field: str,
    value: Any,
) -> None:
    kb = await base(client, "Fees", {"searchMode": "keyword"})
    await pushed(client, [kb], "Charge", EVERY_TERM)
    searched = await client.post("/v1/knowledge-bases/search", json={"kbIds": [kb], "question": QUESTION, field: value})
    queried = await client.post(f"/v1/knowledge-bases/{kb}/query", json={"question": QUESTION, field: value})
    for answer in (searched, queried):
        assert answer.status_code == 400, answer.text
        error = answer.json()["error"]
        assert error["code"] == "unsupported_field" and field in error["message"], error


async def test_a_query_also_searches_the_further_bases_it_names_and_skips_one_the_caller_cannot_read(
    client: httpx.AsyncClient,  # noqa: F811
) -> None:
    first = await base(client, "Fees", {"searchMode": "keyword", "rerank": False})
    second = await base(client, "Freight", {"searchMode": "keyword", "rerank": False})
    await pushed(client, [first], "Charge", EVERY_TERM)
    await pushed(client, [second], "Pallets", "The pallet surcharge is 40 dollars for each pallet over the tenth.")
    # The other team's base answers the question at least as well as the readable one, so searching it would show.
    fraud = {"name": "Fraud", "owner": "b@x.com", "retrieval": {"searchMode": "keyword", "rerank": False}}
    other_team = {"X-Team-Id": "team_fraud"}
    theirs = data(await client.post("/v1/knowledge-bases", json=fraud, headers=other_team), 201)
    page = {"title": "Fraud pallets", "text": "The pallet surcharge is 95 dollars for each pallet held for checks."}
    data(await client.post(f"/v1/knowledge-bases/{theirs['id']}/pages", json=page, headers=other_team), 201)
    question = "what is the pallet surcharge"
    body = {"kbIds": [theirs["id"]], "question": question}
    held = data(await client.post("/v1/knowledge-bases/search", json=body, headers=other_team))["passages"]
    assert [p["title"] for p in held] == ["Fraud pallets"], f"the other team's own search of its base found {held}"
    assert (await client.get(f"/v1/knowledge-bases/{theirs['id']}")).status_code == 404, "the caller reads that base"

    async def asked(also: list[str]) -> list[tuple[str, str, str]]:
        found = data(
            await client.post(f"/v1/knowledge-bases/{first}/query", json={"question": question, "alsoKbIds": also})
        )
        return [(p["kbId"], p["title"], p["text"]) for p in found["passages"]]

    both = await asked([second])
    assert [(kb, title) for kb, title, _ in both] == [(second, "Pallets")], both
    walled = await asked([second, theirs["id"]])
    leaked = [(kb, title) for kb, title, text in walled if kb == theirs["id"] or "95 dollars" in text]
    assert leaked == [], f"passages of a base the caller cannot read: {leaked}"
    assert walled == both, walled
