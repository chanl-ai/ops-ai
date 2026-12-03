"""Spike: an openai-compatible connection's whole chat and embedding calls sent through LiteLLM in process, behind
`models_call_through_litellm`. Streams, Azure, Bedrock and the scripted provider keep models-service's own client.

The key, base URL, retries and the fallback alias go with each call; nothing is set on LiteLLM's module-wide state
but its switches for logging and callbacks. LiteLLM opens its own HTTP clients: the app's one provider client
(`create_models_app`'s `upstream`) is not used on this path.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import cache
from types import ModuleType
from typing import Any, cast

import httpx

from ops_service_kit.http import Json, JsonValue
from ops_service_kit.logging import get_logger
from ops_service_kit.narrow import Malformed

from .providers import (
    Completion,
    Embedded,
    OpenAICompatibleProvider,
    ProviderError,
    _completion,  # pyright: ignore[reportPrivateUsage]
    answered,
)

log = get_logger(__name__)


@cache
def litellm_module() -> ModuleType:
    """LiteLLM, imported on the first call that uses it, so an install with the setting off never loads it. Two of its
    import-time actions are switched off first, and only through the environment, which is where LiteLLM reads them:
    fetching its price map from GitHub's main branch, and loading a `.env` file from the working folder."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
    # Imported here, not at the top: with the setting off the service never pays LiteLLM's import.
    import litellm  # noqa: PLC0415

    # No prompt or answer text in LiteLLM's own logging, and no callbacks: the call log is models-service's.
    litellm.turn_off_message_logging = True
    litellm.suppress_debug_info = True
    litellm.callbacks, litellm.success_callback, litellm.failure_callback = [], [], []
    return litellm


@dataclass(frozen=True)
class Fallback:
    """The second alias's connection and model, resolved and cleared by the app as the first one was."""

    alias: str
    base_url: str
    model_id: str
    api_key: str | None


def _refused(e: Exception) -> ProviderError:
    """A LiteLLM exception read back as models-service's provider failure. On a 401 or 403 LiteLLM's message quotes the
    provider's body, which can echo the key, so only the status and the exception's type reach the log."""
    litellm = litellm_module()
    status = getattr(e, "status_code", None)
    name = type(e).__name__
    if isinstance(e, litellm.Timeout):
        return ProviderError("provider_timeout", why=f"provider_timeout: {name}")
    if isinstance(e, litellm.APIConnectionError) or not isinstance(status, int) or status < 400:
        return ProviderError("provider_unreachable", why=f"provider_unreachable: {name}")
    code = answered(status)
    why = f"provider answered {status}: {name}"
    return ProviderError(code, why=why)


class LiteLLMProvider(OpenAICompatibleProvider):
    """`complete` and `embed` through `litellm.acompletion` and `litellm.aembedding`; `stream` is the parent's."""

    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        client: httpx.AsyncClient,
        *,
        retries: int,
        timeout: float,
        fallback: Fallback | None = None,
    ) -> None:
        super().__init__(base_url, api_key, client)
        self.retries, self.timeout, self.fallback = retries, timeout, fallback
        # The alias and model that answered the last call, and how many fallbacks were tried before it.
        self.served: tuple[str, int] | None = None

    def _target(self, model_id: str) -> dict[str, Any]:
        return {"model": f"openai/{model_id}", "api_base": self.base_url, "api_key": self.api_key or "none"}

    async def complete(self, model_id: str, body: Json) -> Completion:
        litellm = litellm_module()
        knobs = {k: v for k, v in body.items() if k not in ("model", "stream", "stream_options")}
        extra: dict[str, Any] = {}
        if self.fallback is not None:
            f = self.fallback
            extra["fallbacks"] = [
                {"model": f"openai/{f.model_id}", "api_base": f.base_url, "api_key": f.api_key or "none"}
            ]
        try:
            r = await litellm.acompletion(
                **self._target(model_id), **knobs, num_retries=self.retries, timeout=self.timeout, **extra
            )
        except Exception as e:
            raise _refused(e) from e
        answer: dict[str, JsonValue] = r.model_dump()
        hidden = cast(dict[str, Any], getattr(r, "_hidden_params", None) or {})
        headers = cast(dict[str, Any], hidden.get("additional_headers") or {})
        tried = int(headers.get("x-litellm-attempted-fallbacks") or 0)
        self.served = (str(answer.get("model") or model_id), tried)
        log.info("litellm_served", model=self.served[0], attempted_fallbacks=tried)
        try:
            return _completion(answer)
        except (ValueError, Malformed) as e:
            raise ProviderError(why=f"provider answer malformed: {e}") from e

    async def embed(self, model_id: str, inputs: list[str], dimensions: int | None) -> Embedded:
        litellm = litellm_module()
        # LiteLLM refuses `dimensions` for a model its price map does not list as taking it; the alias's model is the
        # account's choice, so the width is passed through as asked.
        extra: dict[str, Any] = (
            {"dimensions": dimensions, "allowed_openai_params": ["dimensions"]} if dimensions is not None else {}
        )
        try:
            r = await litellm.aembedding(
                **self._target(model_id), input=inputs, num_retries=self.retries, timeout=self.timeout, **extra
            )
        except Exception as e:
            raise _refused(e) from e
        rows = sorted(r.data, key=lambda d: int(d["index"]))
        if len(rows) != len(inputs):
            raise ProviderError(why=f"provider returned {len(rows)} vectors for {len(inputs)} inputs")
        usage = getattr(r, "usage", None)
        return Embedded([list(map(float, d["embedding"])) for d in rows], int(getattr(usage, "prompt_tokens", 0) or 0))
