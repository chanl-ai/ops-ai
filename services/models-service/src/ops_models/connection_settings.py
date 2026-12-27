"""The install's model connection, read and checked by models-service alone, so no other
service can fail to start over it, under the names the OpenAI and Azure OpenAI clients read.

OPENAI_API_BASE alone, or OPENAI_API_TYPE=openai, is an OpenAI-compatible endpoint called with a bearer key: vLLM,
Ollama, LiteLLM, a gateway, or api.openai.com (the default base for `openai`). OPENAI_API_TYPE=azure makes
OPENAI_API_BASE an Azure resource's endpoint, called with the `api-key` header; OPENAI_API_VERSION is then required and
OPENAI_API_REGION is optional, only flagging an answer from another region. OPENAI_BASE_URL, the OpenAI SDK's name that
make setup writes, is read as OPENAI_API_BASE. Only a combination that cannot work stops start-up, naming the variable.
OPS_PROVIDER_MODEL_ID names the provider's model the shared default's aliases call, and OPS_PROVIDER_KEY_NAME the
saved provider key it signs in with; no key name is a keyless endpoint (a self-hosted model, the fake). The key itself
is OPENAI_API_KEY in dev (scripts/stack.sh saves it as provider key `openai`) and a saved provider key on an install;
it is read here only through OPS_PROVIDER_KEY_ENV, the name of a secret variable (staging's OPENAI_API_KEY)."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import SettingsConfigDict

from ops_service_kit.settings import ScopedSettings, named_env_value

# Azure's v1 API: no dated version, the deployment sent as `model`. A dated version builds the deployment path;
# 2024-10-21 is the first GA whose streams carry usage under stream_options.include_usage, and an older one streams
# none, so a call's spend would read zero.
AZURE_OPENAI_V1 = "v1"
AZURE_OPENAI_MIN_VERSION = "2024-10-21"
_DATED_VERSION = re.compile(r"^\d{4}-\d{2}-\d{2}(-preview)?$")


def is_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def azure_openai_problem(endpoint: str | None, api_version: str | None) -> tuple[str, str] | None:
    """The first thing wrong with an Azure OpenAI connection, as (field, why) with field endpoint or api_version; None
    when it can be called. The region is never a reason: it only flags an answer from elsewhere. One rule for these
    settings and the connection route."""
    if not is_url(endpoint or ""):
        return "endpoint", "is the resource's endpoint, such as https://<resource>.openai.azure.com"
    parts = urlsplit(endpoint or "")
    if parts.path.strip("/") or parts.query:
        return (
            "endpoint",
            # The host alone: the address as written may hold a password, and this line is printed and returned.
            f"is the resource's endpoint with no path (https://{parts.hostname}); the path is built from it",
        )
    if not api_version:
        return "api_version", f"is missing: {AZURE_OPENAI_V1}, or a dated version from {AZURE_OPENAI_MIN_VERSION} on"
    if api_version != AZURE_OPENAI_V1:
        if not _DATED_VERSION.match(api_version):
            return "api_version", f"{api_version!r} is neither {AZURE_OPENAI_V1} nor a date such as 2024-10-21"
        if api_version[:10] < AZURE_OPENAI_MIN_VERSION:
            return "api_version", (
                f"{api_version} is older than {AZURE_OPENAI_MIN_VERSION}, whose streams carry no usage, so spend would "
                "read zero"
            )
    return None


_NAMES = {"endpoint": "OPENAI_API_BASE", "api_version": "OPENAI_API_VERSION"}


class ModelConnectionSettings(ScopedSettings):
    # An empty value is unset, as in the shared settings, so a compose file can name a variable and leave it blank.
    model_config = SettingsConfigDict(extra="ignore", env_ignore_empty=True)

    openai_api_type: Literal["openai", "azure"] | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_TYPE")
    )
    openai_api_base: str | None = Field(
        default=None, validation_alias=AliasChoices("OPENAI_API_BASE", "OPENAI_BASE_URL")
    )
    openai_api_version: str | None = Field(default=None, validation_alias=AliasChoices("OPENAI_API_VERSION"))
    openai_api_region: str | None = Field(default=None, validation_alias=AliasChoices("OPENAI_API_REGION"))
    # The model the shared default's `default` and `assistant` call; unset, each calls a model of its own name, which
    # the fake and a gateway that maps names answer.
    provider_model_id: str | None = Field(default=None, validation_alias=AliasChoices("OPS_PROVIDER_MODEL_ID"))
    # The model the install's embedding alias (OPS_EMBEDDING_ALIAS) calls, written at start-up when that alias is
    # missing. Unset, an OpenAI connection uses text-embedding-3-small; an Azure resource writes none until it names
    # its embedding deployment here.
    provider_embedding_model_id: str | None = Field(
        default=None, validation_alias=AliasChoices("OPS_PROVIDER_EMBEDDING_MODEL_ID")
    )
    # The name of the saved provider key the shared connection signs in with.
    provider_key_name: str | None = Field(default=None, validation_alias=AliasChoices("OPS_PROVIDER_KEY_NAME"))

    # The name of an environment variable holding the key itself (a Fly secret, OPENAI_API_KEY on staging). Start-up
    # copies its value into the shared scope as the key OPS_PROVIDER_KEY_NAME, so a rotated secret reaches the next
    # start; empty, the key is whatever an admin saved. Named but empty stops start-up: no silent fallback to no key.
    provider_key_env: str | None = Field(default=None, validation_alias=AliasChoices("OPS_PROVIDER_KEY_ENV"))

    def env_key(self) -> str | None:
        """The key the variable named by OPS_PROVIDER_KEY_ENV holds; None when none is named."""
        return named_env_value(self.provider_key_env)

    @model_validator(mode="after")
    def _can_work(self) -> ModelConnectionSettings:
        if self.provider_key_env is not None:
            if self.provider_key_name is None:
                raise ValueError(
                    f"OPS_PROVIDER_KEY_ENV names {self.provider_key_env} but OPS_PROVIDER_KEY_NAME is unset"
                )
            if self.env_key() is None:
                raise ValueError(
                    f"{self.provider_key_env} is not set: chat has no model key. Set it as the app's secret "
                    f"(fly secrets set {self.provider_key_env}=...) and start again"
                )
        if self.openai_api_base is not None and not is_url(self.openai_api_base):
            # Never the value: a key pasted into the wrong variable would be printed by the start.
            raise ValueError("OPENAI_API_BASE is not a URL such as https://api.openai.com/v1")
        if self.openai_api_type == "azure":
            problem = azure_openai_problem(self.openai_api_base, self.openai_api_version)
            if problem is not None:
                raise ValueError(f"OPENAI_API_TYPE=azure: {_NAMES[problem[0]]} {problem[1]}")
        return self
