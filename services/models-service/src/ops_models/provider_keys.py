"""A provider connection's key, by the name it gives (`key_ref`), from the account's provider keys:
models-service's own sealed table, set by account admins on Settings > Model providers. The key of the tenant a call is
for is used; a call that names none is refused before it gets here. A key is kept for a minute so a call does not wait
on the database, and an admin's save or delete drops it at once.

Dev-only exception: the shared dev stack's key may come from settings (`OPS_MODEL_PROVIDER_KEYS`,
filled from .env by scripts/stack.sh), for the install's shared scope only (the shared default model's key); a key
saved there wins over it, and no account's own connection reads it. Outside dev a key in settings stops start-up
(see __main__)."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping

from ops_policy import CipherError
from ops_service_kit.logging import get_logger
from ops_service_kit.tenancy import SHARED_SCOPE
from ops_store import isolation

from .store import ProviderKeyStore

log = get_logger("ops_models.provider_keys")


class ProviderKeys:
    def __init__(
        self,
        store: ProviderKeyStore | None,
        fallback: Mapping[str, str] | None = None,
        *,
        ttl_s: float = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`store` holds the accounts' keys; `fallback` is the dev stack's keys from settings."""
        self.store = store
        self.fallback = dict(fallback or {})
        self.ttl_s = ttl_s
        self.clock = clock
        self._cache: dict[tuple[str, str], tuple[float, str | None]] = {}

    async def get(self, name: str, tenant_id: str) -> str | None:
        """The key saved as `name` for the call's tenant (an account, or the shared scope for a call the shared default
        serves), or None when it holds none; the dev settings' keys answer the shared scope only."""
        at = (tenant_id, name)
        hit = self._cache.get(at)
        if hit is not None and self.clock() - hit[0] < self.ttl_s:
            return hit[1]
        value = await self._read(*at)
        if value is None and tenant_id == SHARED_SCOPE:
            value = self.fallback.get(name)
        self._cache[at] = (self.clock(), value)
        return value

    def forget(self, tenant_id: str, name: str) -> None:
        """Drops a cached key, so the next call reads what an admin just saved or deleted."""
        self._cache.pop((tenant_id, name), None)

    async def _read(self, tenant_id: str, name: str) -> str | None:
        if self.store is None:
            return None
        try:
            # The transaction acts in the tenant whose key it reads.
            with isolation.scope(tenant_id, None):
                return await self.store.value(tenant_id, name)
        except CipherError:
            # The secrets key changed since the value was sealed: the admin saves the key again. Never the value.
            log.warning("provider_key_unreadable", name=name, tenant_id=tenant_id)
            return None
