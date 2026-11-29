"""Tenant ids an account can never take. The install's shared rows (the shared default model) live under
SHARED_SCOPE in the same per-account tables, held apart by the same row policy; an id starting with an underscore is
reserved for such install scopes, so no account, setting or caller can name one. Every place a tenant id is made or
read from settings calls `reserved_problem`."""

from __future__ import annotations

# The install's shared scope: rows every account may use read-only, changed only by a holder of install.manage.
SHARED_SCOPE = "_install"
RESERVED_PREFIX = "_"


def is_reserved(tenant_id: str | None) -> bool:
    """Whether `tenant_id` names an install scope rather than an account."""
    return bool(tenant_id) and str(tenant_id).startswith(RESERVED_PREFIX)


def reserved_problem(tenant_id: str | None, where: str) -> str | None:
    """The message an id is refused with where it is made or read (`where`, e.g. the setting's name), or None."""
    if not is_reserved(tenant_id):
        return None
    return f"{where} {tenant_id!r} starts with {RESERVED_PREFIX!r}, which is reserved for the install's own scopes"
