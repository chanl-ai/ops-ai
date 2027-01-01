"""Today's reply keys and accepted bodies on the routes no other test pins, held while the store and request layers
move onto the shared components. Every reply is also checked against the app's OpenAPI document (conftest)."""

from __future__ import annotations

from uuid import uuid4

from .conftest import ADMIN, PRICE, SERVICE, Models

ALIAS_KEYS = {
    "providerName",
    "shared",
    "usedBy",
    "name",
    "version",
    "kind",
    "providerId",
    "modelId",
    "clearedSensitivity",
    "inputPerMillion",
    "outputPerMillion",
    "cachedInputPerMillion",
    "cacheWritePerMillion",
    "status",
    "reasoningEffort",
    "images",
}


async def test_the_alias_list_holds_each_aliases_serving_version_only(models: Models) -> None:
    name = f"shape-{uuid4().hex[:8]}"
    version = {"providerId": "prov_scripted", "modelId": "m-1", "clearedSensitivity": "internal", **PRICE}
    made = await models.client.post("/v1/models/aliases", json={**version, "name": name}, headers=ADMIN)
    assert made.status_code == 201, made.text
    again = {**version, "modelId": "m-2", "inputPerMillion": "1.5", "outputPerMillion": "0"}
    added = await models.client.post(f"/v1/models/aliases/{name}/versions", json=again, headers=ADMIN)
    assert added.json()["data"] == {"name": name, "version": 2}

    r = await models.client.get("/v1/models/aliases", params={"ids": name}, headers=SERVICE)

    assert r.status_code == 200
    listed = [a for a in r.json()["data"]["data"] if a["name"] == name]
    assert listed == [
        {
            "name": name,
            "version": 2,
            "kind": "chat",
            "providerId": "prov_scripted",
            "modelId": "m-2",
            "clearedSensitivity": "internal",
            "inputPerMillion": "1.500000",
            "outputPerMillion": "0.000000",
            "cachedInputPerMillion": None,
            "cacheWritePerMillion": None,
            "status": "current",
            "reasoningEffort": None,
            "images": False,
            "providerName": "scripted",
            # A service reads the list without counts.
            "usedBy": None,
            # The account's own alias; a shared one not shadowed by it is listed with shared true.
            "shared": False,
        }
    ]
    names = [a["name"] for a in r.json()["data"]["data"]]
    assert len(names) == len(set(names))
    assert all(set(a) == ALIAS_KEYS for a in r.json()["data"]["data"])


async def test_a_body_takes_camel_or_snake_names_and_refuses_an_unknown_one(models: Models) -> None:
    camel = {"id": f"workflow:shape-{uuid4().hex[:8]}", "kind": "workflow", "budget": "1", "rateLimitPerMinute": 5}
    snake = {"id": f"workflow:shape-{uuid4().hex[:8]}", "kind": "workflow", "budget": "1", "rate_limit_per_minute": 7}
    for body, limit in ((camel, 5), (snake, 7)):
        r = await models.client.post("/v1/models/keys", json=body, headers=SERVICE)
        assert r.status_code == 201, r.text
        assert set(r.json()["data"]) == {"id", "secret"}
        listed = await models.client.get("/v1/models/keys", params={"ids": body["id"]}, headers=SERVICE)
        keys = listed.json()["data"]["data"]
        assert next(k for k in keys if k["id"] == body["id"])["rateLimitPerMinute"] == limit

    unknown = {**camel, "id": f"workflow:shape-{uuid4().hex[:8]}", "colour": "red"}
    r = await models.client.post("/v1/models/keys", json=unknown, headers=SERVICE)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "validation_failed"
