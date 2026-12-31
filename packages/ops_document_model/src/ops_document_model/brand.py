# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""A team's brand: what one holds, what a team without one has, and why a value is refused."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from pydantic import AfterValidator, Field, JsonValue, ValidationError
from pydantic.alias_generators import to_camel

from ops_contracts import pieces as p
from ops_contracts.theme import DEFAULT_LOOK
from ops_contracts.wire import ReplyShape

NAME_MAX = 200

_Hex = Annotated[str, Field(pattern=r"^[0-9A-Fa-f]{6}$"), AfterValidator(str.upper)]
_Name = Annotated[str, Field(max_length=NAME_MAX, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]*$")]
_FileId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]


class BrandColors(ReplyShape):
    brand: _Hex = DEFAULT_LOOK.colors.brand
    accent: _Hex = DEFAULT_LOOK.colors.accent
    text: _Hex = DEFAULT_LOOK.colors.text


class Brand(ReplyShape):
    """A brand, whole. What is left out is the standard look's, so `Brand()` is what a team without one has."""

    name: _Name = ""
    colors: BrandColors = Field(default_factory=BrandColors)
    chart: list[_Hex] = Field(
        default_factory=lambda: list(DEFAULT_LOOK.chart), min_length=1, max_length=p.THEME_CHART_MAX
    )
    heading_font: p.ThemeFont = "Cambria"
    text_font: p.ThemeFont = "Calibri"
    text_size: p.ThemeSize = 11
    logo_file_id: _FileId | None = None
    # The logo for a dark background, such as a cover.
    logo_on_brand_file_id: _FileId | None = None
    header: p.Zone | None = None
    footer: p.Zone | None = None

    def pictures(self) -> list[tuple[str, str]]:
        """Each picture it names, as the field that names it and the file id."""
        named = [("logoFileId", self.logo_file_id), ("logoOnBrandFileId", self.logo_on_brand_file_id)]
        for field, zone in (("header", self.header), ("footer", self.footer)):
            named += [(field, file_id) for file_id in (zone.pictures() if zone else [])]
        return [(field, file_id) for field, file_id in named if file_id is not None]


class BrandRefused(ValueError):
    """A value a brand cannot hold: `field` as the request names it, and why."""

    def __init__(self, field: str, reason: str) -> None:
        super().__init__(f"{field}: {reason}")
        self.field, self.reason = field, reason


def checked(sent: Mapping[str, JsonValue]) -> Brand:
    """The brand these settings make, or the first thing wrong with them."""
    try:
        return Brand.model_validate(dict(sent))
    except ValidationError as error:
        first = error.errors()[0]
        path = [to_camel(str(part)) for part in first["loc"]]
        field = ".".join(path[:2]) if path[0] == "colors" else path[0]
        raise BrandRefused(field, str(first["msg"]).removeprefix("Value error, ")) from None
