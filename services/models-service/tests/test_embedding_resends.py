"""An embedding call on an openai-compatible connection, by failure mode: a request the provider did not process (a 503,
a refused connect) no longer sent again, and a request it may have billed (a read timeout) sent again, by the router or
by the OpenAI client under it, which resends an embedding by itself unless held at none (`_sent_once`). Every test
counts the provider's hits against the rows written."""

from __future__ import annotations

import pytest

from .conftest import Models
from .test_litellm_provider import keyless_alias, rigged, rows


@pytest.mark.parametrize(
    ("step", "status", "hits"),
    [
        ("503", 200, 2),
        ("connect", 200, 2),
        # A read timeout came after the provider had the request: sent once, answered as the provider being slow.
        ("timeout", 504, 1),
    ],
)
async def test_an_embedding_is_sent_again_only_when_the_provider_did_not_process_it(
    models: Models, *, step: str, status: int, hits: int
) -> None:
    async with rigged(models) as rig:
        alias = await keyless_alias(rig, "embedding")
        rig.upstream.steps["gpt-local"] = [step]
        sent = {"Authorization": f"Bearer {rig.secret}", "X-Tenant-Id": "local"}
        body = {"model": alias, "input": ["Is case DSP-2210 open?"]}
        r = await rig.models.client.post("/v1/models/embeddings", json=body, headers=sent)
        seen = [(h[1], round(h[2] - rig.upstream.hits[0][2], 1)) for h in rig.upstream.hits]
        assert (r.status_code, len(rig.upstream.hits)) == (status, hits), f"{r.text}, hits (step, at) {seen}"
        found = await rows(rig.models, rig.key_id)
        assert len(found) == len(rig.upstream.hits), found
