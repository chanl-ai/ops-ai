"""A thumbs-down from the embedded chat, by failure mode: the widget has no route for it, so nobody hears the answer
was wrong; one person's session writes feedback on another person's answer; and a page on another origin is refused
the method by the preflight."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from .test_widget_embed import (
    INTRANET,
    VIEWER,
    client,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
    deploy,
    page,
    session,
    thread,
)

WRONG: dict[str, Any] = {"rating": "down", "reason": "That is last year's limit."}


async def answered(http: AsyncClient) -> tuple[str, str, str]:
    """The banker's widget conversation with one answer: the message's path, the thread's path and their session."""
    dep = (await deploy(http))["id"]
    token = await session(http, dep)
    at = f"/v1/widget/{dep}/threads/{await thread(http, dep, token)}"
    sent = await http.post(
        f"{at}/messages", json={"content": "hello"}, headers={**page(token), "Accept": "text/event-stream"}
    )
    assert sent.status_code == 200, sent.text
    messages = (await http.get(at, headers=page(token))).json()["data"]["messages"]
    mid = next(m["id"] for m in messages if m["role"] == "assistant")
    return f"{at}/messages/{mid}", at, token


async def kept(http: AsyncClient, at: str, token: str) -> dict[str, Any]:
    messages = (await http.get(at, headers=page(token))).json()["data"]["messages"]
    answer: dict[str, Any] = next(m for m in messages if m["role"] == "assistant")
    return answer.get("feedback") or {}


async def test_a_thumbs_down_from_the_embed_is_kept_with_its_reason(
    client: AsyncClient,  # noqa: F811
) -> None:
    message, at, token = await answered(client)
    said = await client.patch(message, json={"feedback": WRONG}, headers=page(token))
    assert said.status_code == 200, said.text
    assert (await kept(client, at, token)).items() >= WRONG.items(), await kept(client, at, token)


async def test_another_persons_session_writes_no_feedback_on_the_answer(
    client: AsyncClient,  # noqa: F811
) -> None:
    message, at, token = await answered(client)
    own = await client.patch(message, json={"feedback": WRONG}, headers=page(token))
    assert own.status_code == 200, own.text
    dep = message.split("/")[3]
    minted = await client.post(f"/v1/widget/{dep}/session", headers={**VIEWER, "Origin": INTRANET})
    assert minted.status_code == 201, minted.text
    other = await client.patch(
        message, json={"feedback": {"rating": "up"}}, headers=page(minted.json()["data"]["session"])
    )
    assert other.status_code == 404, other.text
    assert (await kept(client, at, token)).get("rating") == "down"


async def test_the_preflight_lets_a_listed_page_send_feedback(
    client: AsyncClient,  # noqa: F811
) -> None:
    message, _, _ = await answered(client)
    asked = {"Origin": INTRANET, "Access-Control-Request-Method": "PATCH"}
    preflight = await client.options(message, headers=asked)
    assert "PATCH" in preflight.headers["access-control-allow-methods"], preflight.headers
