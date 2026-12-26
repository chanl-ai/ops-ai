"""Which model aliases an agent may name: models-service's chat aliases when it is configured, else only the
runtime's own alias. GET /v1/model-aliases lists them for the agent picker, and a publish request is refused when its
agent names an alias outside the same set."""

from __future__ import annotations

from collections.abc import Mapping
from typing import NotRequired, Protocol, TypedDict, cast

from ops_agents.activities.agent_limits import limits_of
from ops_identity import ServiceCallError, ServiceClient, ServiceUnreachable
from ops_identity.client import segment
from ops_service_kit.errors import ApiError, Unprocessable
from ops_service_kit.http import Json


class ServingAlias(TypedDict):
    """The fields of models-service's alias row this reads."""

    name: str
    kind: str
    clearedSensitivity: NotRequired[str | None]
    inputPerMillion: NotRequired[str | None]
    outputPerMillion: NotRequired[str | None]
    shared: NotRequired[bool]


class Paging(TypedDict):
    hasNext: bool


class AliasPage(TypedDict):
    """One page of `GET /v1/models/aliases` (the shared list contract), as far as this reads it."""

    data: list[ServingAlias]
    pagination: Paging


class ModelsUnavailable(ApiError):
    status = 503
    code = "models_unavailable"


class ModelAliases(Protocol):
    async def chat_models(self) -> list[Json]:
        """Wire rows, `{name, kind: "chat"}` plus clearance and prices when models-service knows them."""
        ...

    async def knobs(self, alias: str) -> Json:
        """models-service's knobs reply for the alias: `knobs` is a JSON Schema object of only the settings its model
        takes. Unprocessable `unknown_model_alias` when models-service has no such alias."""
        ...


# Without models-service nothing is known about the runtime alias's model, so no setting can be checked or saved.
NO_KNOBS: Json = {"type": "object", "additionalProperties": False, "properties": {}, "x-catalogued": False}


async def chat_aliases(aliases: ModelAliases) -> set[str]:
    return {str(a["name"]) for a in await aliases.chat_models()}


class StaticModelAliases:
    """A fixed set of aliases; each takes the knobs in `knobs` (none unless given), as a catalogued model's would."""

    def __init__(self, names: set[str], knobs: Json | None = None) -> None:
        self.names = names
        self.knob_schema = knobs

    async def chat_models(self) -> list[Json]:
        return [{"name": n, "kind": "chat"} for n in sorted(self.names)]

    async def knobs(self, alias: str) -> Json:
        if alias not in self.names:
            raise _unknown(alias, self.names)
        if self.knob_schema is not None:
            return {"alias": alias, "version": 1, "modelId": alias, "catalogued": True, "knobs": self.knob_schema}
        return {"alias": alias, "version": 1, "modelId": alias, "catalogued": False, "knobs": NO_KNOBS}


def _unknown(alias: str, known: set[str]) -> Unprocessable:
    return Unprocessable(
        f"Model alias {alias} is not one models-service serves. Aliases: {', '.join(sorted(known))}.",
        code="unknown_model_alias",
    )


class HttpModelAliases:
    """GET /v1/models/aliases on models-service through ServiceClient; chat aliases only. With no client (no service
    signing key) the list is unavailable."""

    def __init__(self, models: ServiceClient | None) -> None:
        self.models = models

    async def chat_models(self) -> list[Json]:
        if self.models is None:
            raise ModelsUnavailable("models-service cannot be called: no service signing key")
        rows: list[ServingAlias] = []
        page = 1
        try:
            # Every page: the picker offers every chat alias, and the list holds a page of them at a time.
            while True:
                body = cast(AliasPage, await self.models.get("/v1/models/aliases", params={"page": page}))
                rows += body["data"]
                if not body["pagination"]["hasNext"]:
                    break
                page += 1
        except (ServiceCallError, ServiceUnreachable) as e:
            raise ModelsUnavailable(f"models-service did not answer the alias list: {e}") from e
        return [
            {
                "name": str(a["name"]),
                "kind": "chat",
                "clearedSensitivity": a.get("clearedSensitivity"),
                "inputPerMillion": a.get("inputPerMillion"),
                "outputPerMillion": a.get("outputPerMillion"),
                "shared": bool(a.get("shared", False)),
            }
            for a in rows
            if a["kind"] == "chat"
        ]

    async def knobs(self, alias: str) -> Json:
        if self.models is None:
            raise ModelsUnavailable("models-service cannot be called: no service signing key")
        try:
            path = f"/v1/models/aliases/{segment(alias)}/knobs"
        except ValueError as e:
            raise _unknown(alias, set()) from e
        try:
            return cast(Json, await self.models.get(path))
        except ServiceCallError as e:
            if e.status == 404:
                raise _unknown(alias, set()) from e
            raise ModelsUnavailable(f"models-service did not answer the alias's knobs: {e}") from e
        except ServiceUnreachable as e:
            raise ModelsUnavailable(f"models-service did not answer the alias's knobs: {e}") from e


def model_setting_problem(values: Mapping[str, float | int | str], schema: Json, model: str) -> str | None:
    """The first knob in `values` the alias's knobs schema refuses, as a sentence naming it, the model and what it
    takes; None when all fit. The schema is models-service's (`catalog.knob_schema`): only the knobs the model takes."""
    properties = cast(dict[str, Json], schema.get("properties") or {})
    for name, value in values.items():
        knob = properties.get(name)
        if knob is None:
            offered = ", ".join(sorted(properties)) or "none"
            return f"{name} is not a setting {model} takes. It takes: {offered}."
        title = str(knob.get("title") or name)
        if knob.get("type") == "string":
            allowed = cast(list[str] | None, knob.get("enum"))
            if not isinstance(value, str) or (allowed is not None and value not in allowed):
                return f"{title} is one of {', '.join(allowed or [])}."
            continue
        if isinstance(value, str) or (knob.get("type") == "integer" and not isinstance(value, int)):
            return f"{title} is a {'whole number' if knob.get('type') == 'integer' else 'number'}."
        lo, hi = cast(float | None, knob.get("minimum")), cast(float | None, knob.get("maximum"))
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            return f"{title} is from {lo if lo is not None else 'any'} to {hi if hi is not None else 'any'}."
        on = cast(float | None, knob.get("x-minimum-on"))
        if on is not None and 0 < value < on:
            return f"{title} is 0 (off) or at least {on}."
    return None


async def check_temperature_range(aliases: ModelAliases, stored: Json, runtime_alias: str, *, at_publish: bool) -> None:
    """A temperature range callers may pick from is a temperature every turn carries, on whichever allowed model the
    turn switches to (activities/overrides.py), so the agent's own model and each allowed one must take it: 422
    `model_setting_invalid` naming the model and setting. A draft may name an alias models-service does not serve yet,
    so a save judges only served ones; a publish refuses an unserved alias and judges every one, since the alias may
    have been created on a model that takes no temperature after the save. Both need models-service
    (503 `models_unavailable` when it does not answer): a save that names a model alias already asks it for the alias
    list, so the range check adds no new dependency."""
    if "limits" not in stored or (t := limits_of(stored).temperature) is None:
        return
    own = str(stored.get("model") or "") or runtime_alias
    allowed = [m or runtime_alias for m in limits_of(stored).allowed_models]
    served = await chat_aliases(aliases)
    for alias in dict.fromkeys(a for a in [own, *allowed] if a):
        if alias not in served:
            if at_publish:
                raise _unknown(alias, served)
            continue
        held = await aliases.knobs(alias)
        model = str(held.get("modelId") or alias)
        if (why := model_setting_problem({"temperature": t.default}, cast(Json, held["knobs"]), model)) is not None:
            raise Unprocessable(why, code="model_setting_invalid", details={"alias": alias})
