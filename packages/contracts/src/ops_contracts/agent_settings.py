"""The settings a stored agent version holds, as two versions are compared: what the change list names and what the
review policy weighs. Each setting left at its default is left out, so a version that spells a default out equals one
that never named it; `evals` alone is kept however empty (`settings_of`). The spec that writes a version is
`ops_agents.domain.agent_spec`; the registry's store, which may not import it, reads the same keys from here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, cast

from pydantic import JsonValue

type _Object = dict[str, JsonValue]

# The stored version keeps the spec document it was saved from under this key.
DOCUMENT_KEY: Final = "specDocument"
# Kept only in the document: the version has no key of its own for them.
DOCUMENT_ONLY: Final = frozenset({"agents", "sandbox", "hooks", "output", "evals"})
# The parts of the document's loop that the stored caps and patterns hold.
_LOOP_STORED: Final = frozenset({"maxSteps", "maxToolCalls", "parallelReads"})

# What a version without the key runs as.
_ABSENT: Final[Mapping[str, JsonValue]] = {
    "toolIds": [],
    "collections": [],
    "suggestions": [],
    "accounts": {},
    "skillPins": [],
    "guardrailPins": [],
    "widgetPins": [],
    "skillMenu": "team",
    "allTeamKnowledgeBases": False,
}
# The settings that are objects, with what each part left out runs as; a part that is null is left out too. An object
# with every part at its default is the setting left out.
_PARTS: Final[Mapping[str, Mapping[str, JsonValue]]] = {
    "modelSettings": {},
    "patterns": {"thinking": "default", "parallelReads": True},
    "widgets": {"compose": False},
    "tools": {"pinned": []},
    "memory": {"enabled": True},
}
_DOCUMENT_PARTS: Final[Mapping[str, Mapping[str, JsonValue]]] = {
    "sandbox": {"size": "standard", "secrets": [], "approve": [], "files": []},
    "hooks": {"beforeModel": [], "afterModel": [], "beforeTool": [], "afterTool": []},
    "output": {"maxRounds": 2},
    "evals": {"repeat": 1, "cases": [], "gate": {}},
}
_LOOP_PARTS: Final[Mapping[str, Mapping[str, JsonValue]]] = {
    "auto": {"replans": 2},
    "plan_execute": {"replans": 2, "showPlan": True, "reviewPlan": False},
    "swarm": {"maxHandoffs": 4},
    "evaluator": {"maxRounds": 2},
    "long_running": {"maxMinutes": 60, "background": False},
}
_MEMORY_KINDS: Final = {"fact", "preference", "episode"}
_PUBLIC_KEY_MAY: Final = {"tools", "knowledge", "budget", "outputSchema", "variables"}
# The caller limits `_limits_unset` weighs.
_LIMITS: Final = frozenset(
    {
        "allowedModels",
        "defaultModel",
        "temperature",
        "budget",
        "allowedKnowledgeBaseIds",
        "switchableToolIds",
        "switchableWidgetIds",
        "callersMayAddInstructions",
        "publicKeyMay",
    }
)


def settings_of(stored: Mapping[str, JsonValue]) -> _Object:
    """Every setting `stored` holds that is not at its default: each stored key, so a new one is compared without being
    named here, and what only the document holds as `specDocument.<field>`. The document repeats the version's own
    keys, so it is left out itself, as are a seed's fragments, which split its instructions. `evals` is kept whenever
    the document names it: even an empty one replaces the agent's saved cases in the publish check
    (`agent_spec.eval_set`)."""
    out: _Object = {}
    for key, value in stored.items():
        if key in (DOCUMENT_KEY, "fragments") or (key in _ABSENT and value == _ABSENT[key]):
            continue
        if key == "limits" and _limits_unset(value, stored):
            continue
        kept = _without(value, _PARTS[key]) if key in _PARTS else value
        if key == "memory" and isinstance(kept, dict) and _names(kept.get("kinds")) == _MEMORY_KINDS:
            del kept["kinds"]
        if key not in _PARTS or kept:
            out[key] = kept
    doc = _object(_object(stored.get(DOCUMENT_KEY)).get("written"))
    for key in DOCUMENT_ONLY:
        kept = _without(doc.get(key), _DOCUMENT_PARTS.get(key, {}))
        if kept or (key == "evals" and isinstance(kept, dict)):
            out[f"{DOCUMENT_KEY}.{key}"] = kept
    loop = {k: v for k, v in _object(doc.get("loop")).items() if k not in _LOOP_STORED}
    loop = _without(loop, _LOOP_PARTS.get(str(loop.get("kind")), {}))
    if loop and loop != {"kind": "auto"}:
        out[f"{DOCUMENT_KEY}.loop"] = loop
    return out


def _object(value: JsonValue) -> _Object:
    return value if isinstance(value, dict) else {}


def _names(value: JsonValue) -> set[str]:
    return {str(v) for v in value} if isinstance(value, list) else set()


def _without(value: JsonValue, defaults: Mapping[str, JsonValue]) -> JsonValue:
    """`value` without the parts that are null or at their default; a value that is not an object is as it was."""
    if not isinstance(value, dict):
        return value
    return {k: v for k, v in value.items() if v is not None and (k not in defaults or v != defaults[k])}


def _limits_unset(limits: JsonValue, stored: Mapping[str, JsonValue]) -> bool:
    """Whether `limits` lets a caller do exactly what a version with none lets them (activities/agent_limits.py
    `default_limits`): the agent's own model and knowledge bases, and every granted tool and pinned widget may be
    switched off. A limit not in `_LIMITS` is a set one."""
    if not limits:
        return True
    if not isinstance(limits, dict) or limits.keys() - _LIMITS:
        return False
    model = str(stored.get("model") or "")
    pins = cast(list[JsonValue], stored.get("widgetPins") or [])
    may = limits.get("publicKeyMay")
    return (
        limits.get("temperature") is None
        and limits.get("budget") is None
        and not limits.get("callersMayAddInstructions")
        and _names(limits.get("allowedModels")) == {model}
        and limits.get("defaultModel") == model
        and _names(limits.get("allowedKnowledgeBaseIds")) == _names(stored.get("collections"))
        and _names(limits.get("switchableToolIds")) == _names(stored.get("toolIds"))
        and _names(limits.get("switchableWidgetIds")) == {str(_object(p).get("widgetId")) for p in pins}
        and (may is None or _names(may) == _PUBLIC_KEY_MAY)
    )
