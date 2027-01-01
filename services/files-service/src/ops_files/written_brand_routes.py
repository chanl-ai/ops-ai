# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""/v1/files/written/brand: the team's brand. A person's route only: no service acts on it."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from ops_files.app import Caller
from ops_files.store.brands import BrandStore
from ops_files.tenant_files import TenantFiles
from ops_files.written_brand import WrittenBrands
from ops_files.written_models import INVALID, BrandOut, BrandSave
from ops_service_kit.http import Envelope, ok


def written_brand_router(files: TenantFiles, rows: BrandStore) -> APIRouter:
    brands = WrittenBrands(files, rows)
    router = APIRouter(prefix="/v1/files/written", tags=["files"])

    @router.get("/brand", name="get_brand", response_model=Envelope[BrandOut])
    async def get_brand(who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """The team's brand, or the standard look with no version when none is saved."""
        return ok((await brands.read(who)).model_dump(mode="json", by_alias=True))

    @router.put("/brand", name="save_brand", response_model=Envelope[BrandOut], responses={422: INVALID})
    async def save_brand(body: BrandSave, who: Caller) -> JSONResponse:  # pyright: ignore[reportUnusedFunction]
        """Saves the brand, whole, over the version last read (`baseVersion`, null for none). Who manages the team.
        409 `stale_revision` when it was saved since, 422 naming the field a file could not be drawn with."""
        return ok((await brands.save(who, body)).model_dump(mode="json", by_alias=True))

    return router
