# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The default look of a written item, and a look worked out from the settings an item holds."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue, ValidationError

from ops_contracts import pieces as p

_WHITE, _BLACK = "FFFFFF", "000000"

DEFAULT_LOOK = p.ThemeLook(
    heading_font="Cambria",
    text_font="Calibri",
    text_size=11,
    colors=p.ThemeColors(
        brand="143F33",
        accent="C98412",
        text="1F2925",
        muted="5D6963",
        line="D3DAD6",
        tint="F1F5F3",
        on_brand=_WHITE,
    ),
    chart=["05893E", "009A9B", "796EDA", "DA950B", "E6443D"],
)


def _mix(colour: str, towards: str, share: float) -> str:
    """`colour` moved `share` of the way to `towards`."""
    pairs = ((int(colour[n : n + 2], 16), int(towards[n : n + 2], 16)) for n in (0, 2, 4))
    return "".join(f"{round(a + (b - a) * share):02X}" for a, b in pairs)


def _light(colour: str) -> float:
    """How light a colour is to the eye, as the accessibility rules measure it."""
    channels = (int(colour[n : n + 2], 16) / 255 for n in (0, 2, 4))
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def known(held: Mapping[str, JsonValue]) -> p.ThemeChange:
    """What this version knows of a stored look. A newer version may have stored settings and values this one does not
    have, and the item must still open. What a caller sends is not read with this: it is checked and refused."""
    try:
        return p.ThemeChange.model_validate(held)
    except ValidationError as error:
        unknown = {x["loc"][: 2 if x["loc"][:1] == ("colors",) else 1] for x in error.errors()}
    left = {name: value for name, value in held.items() if (name,) not in unknown}
    if isinstance(colours := left.get("colors"), dict):
        left["colors"] = {name: value for name, value in colours.items() if ("colors", name) not in unknown}
    try:
        return p.ThemeChange.model_validate(left)
    except ValidationError:
        # What is left breaks a rule over more than one setting, which names none to leave out.
        return p.ThemeChange()


def answered(whole: Mapping[str, JsonValue]) -> p.ThemeLook:
    """A whole look as another service answers it, which may be a newer one that says more of it."""
    return p.ThemeLook.model_validate(whole, extra="ignore")


def look(held: Mapping[str, JsonValue]) -> p.ThemeLook:
    """The whole look of an item that holds these settings. A colour that goes with the brand or the text is worked
    out only when that one was changed, so the default settings give the default look exactly."""
    change = known(held)
    was = DEFAULT_LOOK.colors
    chosen = change.colors or p.ThemeColorsChange()
    brand, text = chosen.brand or was.brand, chosen.text or was.text
    colours = was.model_copy(update={"brand": brand, "accent": chosen.accent or was.accent, "text": text})
    if text != was.text:
        colours = colours.model_copy(update={"muted": _mix(text, _WHITE, 0.28)})
    if brand != was.brand:
        light = _light(brand)
        on_brand = _WHITE if 1.05 / (light + 0.05) >= (light + 0.05) / 0.05 else _BLACK
        colours = colours.model_copy(
            update={"line": _mix(brand, _WHITE, 0.81), "tint": _mix(brand, _WHITE, 0.94), "on_brand": on_brand}
        )
    return p.ThemeLook(
        heading_font=change.heading_font or DEFAULT_LOOK.heading_font,
        text_font=change.text_font or DEFAULT_LOOK.text_font,
        text_size=change.text_size or DEFAULT_LOOK.text_size,
        colors=colours,
        chart=change.chart or DEFAULT_LOOK.chart,
    )
