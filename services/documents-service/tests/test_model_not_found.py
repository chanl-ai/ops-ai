"""A refusal that names a missing model, as documents-service words it, by failure mode: a read, a split or a page
picture ending as "try again" or as the model being out of reach, when the model is missing on the provider and only an
admin can fix it on Settings > Model providers. models-service is faked at its chat route; each path goes through the
real routes, extractor and model client on the test database."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx
import pytest

from ops_documents.extraction import ModelsService
from ops_documents.picture_reading import PictureReading
from ops_service_kit.model_calls import ModelCalls

from .conftest import Make, Service
from .test_document_types import Prices
from .test_extractions import NOTICE, Floor
from .test_picture_reading import Policy, read_all
from .test_picture_reading import pdf as pictures
from .test_reads import read
from .test_splits import KINDS, PDF, settled, start, teach
from .test_splits import pdf as packet

ADMIN_FIX = "Settings > Model providers"

# What a person is shown, and the models-service code behind it when the path stores one.
Shown = tuple[str | None, str]


def missing_model() -> ModelsService:
    def answer(request: httpx.Request) -> httpx.Response:
        error = {"code": "model_not_found", "message": "The provider does not have the model this alias names."}
        return httpx.Response(502, json={"success": False, "error": error})

    return ModelsService(httpx.AsyncClient(base_url="http://models", transport=httpx.MockTransport(answer)), "key")


async def a_read(s: Service) -> Shown:
    async with s.client as c:
        body = (await read(c, await s.stored(NOTICE), fields=[{"key": "invoice", "type": "text"}])).json()["data"]
    assert body["status"] == "failed", body
    return body["error"]["code"], body["error"]["message"]


async def a_split(s: Service) -> Shown:
    async with s.client as c:
        fid = await s.stored(packet("Bank statement", "Pay stub"), name="packet.pdf", mime=PDF)
        await teach(c, *KINDS)
        failed = await settled(c, await start(c, fid), lambda b: b["status"] in ("done", "failed"))
    assert failed["status"] == "failed", failed
    return failed["error"]["code"], failed["error"]["message"]


async def a_picture(s: Service) -> Shown:
    async with s.client as c:
        fid = await s.stored(pictures("text", "picture"), name="review.pdf", mime="application/pdf")
        body = await read_all(s, c, fid)
    assert body["status"] == "done" and body["pages"][1]["source"] == "none", body
    return None, body["pages"][1]["unreadReason"]


@pytest.mark.parametrize(
    ("path", "code"),
    [
        pytest.param(a_read, "model_not_found", id="extraction"),
        pytest.param(a_split, "model_not_found", id="split"),
        pytest.param(a_picture, None, id="picture"),
    ],
)
async def test_a_model_the_provider_does_not_have_sends_an_admin_to_fix_it_not_a_person_to_try_again(
    make: Make, path: Callable[[Service], Awaitable[Shown]], code: str | None
) -> None:
    models = missing_model()
    seeing = PictureReading(ModelCalls(models.http, models.key, models.alias), Policy(True))
    shown_code, words = await path(make(models, Floor(), Prices(), pictures=seeing))
    assert (shown_code, ADMIN_FIX in words, "Try again" in words) == (code, True, False), words
