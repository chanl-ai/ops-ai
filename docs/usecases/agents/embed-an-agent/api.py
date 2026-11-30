# The use case runner puts docs/usecases/lib (usecase_harness) on the path; pyright alone cannot see it.
# pyright: basic, reportMissingImports=false
"""uc-130 embed an agent, api layer: docs/usecases/agents/embed-an-agent/page.md, steps 1 to 5.

A builder embeds a published agent on two pages of the bank's intranet, reads them back with their sites and keys, and
retires one for good. A viewer may do none of it. The widget's own session calls (a page minting a session, a visitor
starting a conversation) are refused or allowed by services/agents-service/tests/api/test_widget_channels.py and
test_widget_embed.py; no model is called here."""

from __future__ import annotations

from typing import Any

import httpx
from usecase_harness import check, client, data, finish, scratch

INTRANET = "https://intranet.bank.example"


def retire(api: httpx.Client, embed: str) -> httpx.Response:
    return api.post(f"/v1/channels/{embed}/retire")


def settle(run: Any, api: httpx.Client, embeds: list[str]) -> None:
    """An embed has no delete: retiring is its end. The run retires what it embedded, also when it fails, and tells the
    cleanup there is no DELETE /v1/channels/{id} to call."""
    done = [retire(api, e).status_code in (200, 409) for e in embeds]
    check("everything the run embedded is retired", all(done), done)
    run.made[:] = [m for m in run.made if "/v1/channels/" not in m[1]]


def listed(api: httpx.Client, agent: str, **query: Any) -> dict[str, dict[str, Any]]:
    rows = data(api.get("/v1/channels", params={"type": "chat", "agentId": agent, **query}))["data"]
    return {r["id"]: r for r in rows}


with scratch() as run, client("agents", "builder", run) as api, client("agents", "viewer") as viewer:
    embeds: list[str] = []
    try:
        made = data(api.post("/v1/agents", json={"name": run.name("wire-desk"), "role": "Answers wire questions"}))
        live = api.post(f"/v1/agents/{made['id']}/publish-requests", json={"version": made["version"], "note": "embed"})
        assert live.status_code == 201, live.text[:300]
        agent = made["id"]

        body = {"type": "chat", "agentId": agent, "origins": [INTRANET]}
        posted = [api.post("/v1/channels", json=body | {"name": n}) for n in ("Intranet help", "Branch kiosk")]
        embeds += [str(data(r)["id"]) for r in posted if r.status_code == 201]
        one, two = embeds
        rows = listed(api, agent)
        check(
            "1 two embeds of the agent are listed with their sites, no key yet and no conversation",
            [r.status_code for r in posted] == [201, 201]
            and sorted(rows) == sorted([one, two])
            and all(r["embed"]["origins"] == [INTRANET] for r in rows.values())
            and all((r["embed"]["activeKeys"], r["activity7d"]) == (0, 0) for r in rows.values()),
            {"made": [r.status_code for r in posted], "rows": rows},
        )

        refused = [
            viewer.post("/v1/channels", json=body | {"name": "Viewer's embed"}),
            retire(viewer, one),
            viewer.patch(f"/v1/channels/{one}", json={"paused": True}),
        ]
        check(
            "2 a viewer may not embed, pause or retire: each is a 403, and the embed is still live",
            [r.status_code for r in refused] == [403, 403, 403] and one in listed(api, agent),
            [r.status_code for r in refused],
        )

        retired = retire(api, one)
        check(
            "3 the builder retires the first embed",
            retired.status_code == 200 and bool((data(retired) or {}).get("retiredAt")),
            retired.text[:200],
        )

        resumed = api.patch(f"/v1/channels/{one}", json={"paused": False})
        check(
            "4 a retired embed cannot be resumed",
            (resumed.status_code, resumed.json().get("error", {}).get("code")) == (409, "widget_retired"),
            resumed.text[:200],
        )

        live_rows = listed(api, agent)
        every = listed(api, agent, includeRetired="true")
        check(
            "5 the list leaves the retired embed out unless asked, and says when it retired",
            sorted(live_rows) == [two]
            and sorted(every) == sorted([one, two])
            and bool(every[one]["embed"]["retiredAt"]),
            {"live": sorted(live_rows), "every": sorted(every)},
        )
    finally:
        settle(run, api, embeds)
finish()
