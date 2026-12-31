"""Resolves who is calling a service: a platform token, an API key or a service token, to a `Principal`."""

from __future__ import annotations

from .acting_for import HEADER as ACTING_FOR_HEADER
from .acting_for import NO_PERSON as ACTING_FOR_NO_PERSON
from .acting_for import ActingForPerson, ActingForTokens
from .client import (
    Arriving,
    ServiceCallError,
    ServiceClient,
    ServiceUnreachable,
    collector_client,
    own_request_answer,
    segment,
)
from .fastapi import (
    ActingPerson,
    Auth,
    CurrentCaller,
    CurrentPrincipal,
    CurrentService,
    CurrentTenantCaller,
    current_caller,
    current_principal,
    current_service,
    current_tenant_caller,
    install_auth,
)
from .http import http_current_version, http_introspect, http_jwks
from .jwks import JwksCache
from .principal import Principal
from .resolve import KEY_SCOPES, Identity, KeyScope, ServiceAuth, mint_service_token, principal_of
from .service_keys import dev_service_signer, service_signer, service_verifiers

__all__ = [
    "ACTING_FOR_HEADER",
    "ACTING_FOR_NO_PERSON",
    "KEY_SCOPES",
    "ActingForPerson",
    "ActingForTokens",
    "ActingPerson",
    "Arriving",
    "Auth",
    "CurrentCaller",
    "CurrentPrincipal",
    "CurrentService",
    "CurrentTenantCaller",
    "Identity",
    "JwksCache",
    "KeyScope",
    "Principal",
    "ServiceAuth",
    "ServiceCallError",
    "ServiceClient",
    "ServiceUnreachable",
    "collector_client",
    "current_caller",
    "current_principal",
    "current_service",
    "current_tenant_caller",
    "dev_service_signer",
    "http_current_version",
    "http_introspect",
    "http_jwks",
    "install_auth",
    "mint_service_token",
    "own_request_answer",
    "principal_of",
    "segment",
    "service_signer",
    "service_verifiers",
]
