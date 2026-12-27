"""Models as the console reads them: the chat aliases an agent may name (agents-service, generated), and the model
provider connections and keys an account admin keeps on models-service. models-service has no generated layer, since
its other routes take a service token; the routes the console's settings screens call are declared here."""

from __future__ import annotations

from typing import Any, cast

from ._transport import PAGE_MAX, Operation, page_items

SERVICE = "models"
# The shared list contract's query, as models-service takes it on every list route.
_LIST = ("page", "pageSize", "search", "sortBy", "sortOrder", "ids")


def _op(method: str, path: str, *params: str, query: tuple[str, ...] = ()) -> Operation:
    body = "json" if method in ("POST", "PUT") else None
    return {
        "method": method,
        "path": path,
        "pathParams": list(params),
        "query": list(query),
        "headers": [],
        "body": body,
        "stream": False,
    }


OPERATIONS: dict[str, Operation] = {
    "providers": _op("GET", "/v1/models/providers", query=_LIST),
    "add_provider": _op("POST", "/v1/models/providers"),
    "remove_provider": _op("DELETE", "/v1/models/providers/{provider_id}", "provider_id"),
    "keys": _op("GET", "/v1/provider-keys", query=_LIST),
    "save_key": _op("PUT", "/v1/provider-keys/{name}", "name"),
    "remove_key": _op("DELETE", "/v1/provider-keys/{name}", "name"),
    "check_key": _op("POST", "/v1/provider-keys/{name}/check", "name"),
    "key_models": _op(
        "GET", "/v1/provider-keys/{name}/models", "name", query=("provider", "endpoint", "apiVersion", "region")
    ),
    "set_chat_model": _op("PUT", "/v1/models/chat-model"),
    "provider_types": _op("GET", "/v1/models/provider-types"),
    "catalog": _op("GET", "/v1/models/providers/{provider_id}/catalog", "provider_id"),
    "shared_default": _op("GET", "/v1/models/providers/shared"),
}


def _where(provider: str, endpoint: str | None, api_version: str | None, region: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"provider": provider}
    if region:
        out["region"] = region
    if endpoint:
        out["endpoint"] = endpoint
    if api_version:
        out["apiVersion"] = api_version
    return out


class Models:
    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self._t = raw.agents._t

    def _call(self, name: str, path: dict[str, Any] | None = None, body: Any = None, query: Any = None) -> Any:
        return self._t.call(SERVICE, OPERATIONS[name], path or {}, query or {}, {}, body)

    def aliases(self) -> list[dict[str, Any]]:
        """The chat aliases an agent may name, with what each costs and the data it is cleared for."""
        return page_items(self._raw.agents.agents_list_model_aliases())[0]

    def _every(self, name: str, **query: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        more: dict[str, Any] | None = {}
        while more is not None:
            items, more = page_items(self._call(name, query={"pageSize": PAGE_MAX, **query, **more}))
            rows += items
        return rows

    def shared_default(self) -> dict[str, Any]:
        """The install's shared default model as this account sees it: type, model and aliases, with its endpoint,
        region and key name only for the install account's Owner (404 shared_default_off while public sign-up is on)."""
        return cast(dict[str, Any], self._call("shared_default"))

    def providers(self, *, search: str | None = None) -> list[dict[str, Any]]:
        """The account's provider connections, every page (account admins only; 403 admin_only for anyone else)."""
        return self._every("providers", search=search)

    def add_provider(self, body: dict[str, Any]) -> dict[str, Any]:
        return cast(dict[str, Any], self._call("add_provider", body=body))

    def remove_provider(self, provider_id: str) -> Any:
        """Deletes a connection, the retired alias versions on it, and its saved key when no other connection signs
        in with that key; 409 connection_in_use naming the aliases while any is served from it."""
        return self._call("remove_provider", {"provider_id": provider_id})

    def keys(self, *, search: str | None = None) -> list[dict[str, Any]]:
        """The provider keys by name, every page; a key's value is never answered."""
        return self._every("keys", search=search)

    def save_key(self, name: str, value: str) -> dict[str, Any]:
        return cast(dict[str, Any], self._call("save_key", {"name": name}, {"value": value}))

    def remove_key(self, name: str) -> Any:
        return self._call("remove_key", {"name": name})

    def check_key(
        self,
        name: str,
        provider: str,
        endpoint: str | None = None,
        api_version: str | None = None,
        region: str | None = None,
    ) -> Any:
        """Whether the provider accepts the saved key: {ok, reason, models}; `provider` is any registry type id."""
        return self._call("check_key", {"name": name}, _where(provider, endpoint, api_version, region))

    def key_models(
        self,
        name: str,
        provider: str,
        endpoint: str | None = None,
        api_version: str | None = None,
        region: str | None = None,
    ) -> Any:
        """The models (Azure OpenAI: deployments) the saved key reaches."""
        return self._call("key_models", {"name": name}, query=_where(provider, endpoint, api_version, region))

    def provider_types(self) -> Any:
        """The provider types a connection can be made of: each one's fields as a JSON Schema, and whether its models
        can be listed and are catalogued."""
        return self._call("provider_types")

    def catalog(self, provider_id: str) -> Any:
        """The catalogued models of a connection's provider type, with limits, prices and the knobs each takes."""
        return self._call("catalog", {"provider_id": provider_id})

    def alias_knobs(self, name: str) -> Any:
        """The settings an agent on this alias may set, as a JSON Schema of only the knobs its model takes."""
        return self._raw.agents.agents_model_alias_knobs(name)

    def set_chat_model(self, body: dict[str, Any]) -> dict[str, Any]:
        """Points chat at {provider, keyName, model, endpoint?, apiVersion?, inputPerMillion?, outputPerMillion?}.

        Give both prices or neither: with neither, the model catalog prices the model, and a model it does not
        price (an Azure deployment name) is refused with `price_required`."""
        return cast(dict[str, Any], self._call("set_chat_model", body=body))


class AsyncModels:
    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self._t = raw.agents._t

    async def _call(self, name: str, path: dict[str, Any] | None = None, body: Any = None, query: Any = None) -> Any:
        return await self._t.call(SERVICE, OPERATIONS[name], path or {}, query or {}, {}, body)

    async def aliases(self) -> list[dict[str, Any]]:
        return page_items(await self._raw.agents.agents_list_model_aliases())[0]

    async def _every(self, name: str, **query: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        more: dict[str, Any] | None = {}
        while more is not None:
            items, more = page_items(await self._call(name, query={"pageSize": PAGE_MAX, **query, **more}))
            rows += items
        return rows

    async def shared_default(self) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("shared_default"))

    async def providers(self, *, search: str | None = None) -> list[dict[str, Any]]:
        return await self._every("providers", search=search)

    async def add_provider(self, body: dict[str, Any]) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("add_provider", body=body))

    async def remove_provider(self, provider_id: str) -> Any:
        return await self._call("remove_provider", {"provider_id": provider_id})

    async def keys(self, *, search: str | None = None) -> list[dict[str, Any]]:
        return await self._every("keys", search=search)

    async def save_key(self, name: str, value: str) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("save_key", {"name": name}, {"value": value}))

    async def remove_key(self, name: str) -> Any:
        return await self._call("remove_key", {"name": name})

    async def check_key(
        self,
        name: str,
        provider: str,
        endpoint: str | None = None,
        api_version: str | None = None,
        region: str | None = None,
    ) -> Any:
        return await self._call("check_key", {"name": name}, _where(provider, endpoint, api_version, region))

    async def key_models(
        self,
        name: str,
        provider: str,
        endpoint: str | None = None,
        api_version: str | None = None,
        region: str | None = None,
    ) -> Any:
        return await self._call("key_models", {"name": name}, query=_where(provider, endpoint, api_version, region))

    async def provider_types(self) -> Any:
        return await self._call("provider_types")

    async def catalog(self, provider_id: str) -> Any:
        return await self._call("catalog", {"provider_id": provider_id})

    async def alias_knobs(self, name: str) -> Any:
        return await self._raw.agents.agents_model_alias_knobs(name)

    async def set_chat_model(self, body: dict[str, Any]) -> dict[str, Any]:
        return cast(dict[str, Any], await self._call("set_chat_model", body=body))
