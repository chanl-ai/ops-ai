# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""documents-service's job rows and heartbeats (migration documents_0025). A reading or an extraction is one row of
documents_jobs for its whole life, claimed through ops_store.jobs, the one holder of claim and lease. The heartbeats
are one row per process instance, so /health/background on one server reports the readers of every server."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from ops_documents.store.metadata import SYSTEM_ROLE, metadata
from ops_store.background import DbHeartbeats, heartbeats_table
from ops_store.jobs import jobs_table
from ops_store.schema import TENANT_SCOPED, team_owned

documents_jobs = jobs_table(metadata, "documents_jobs", info={**TENANT_SCOPED, **team_owned("team")})

# Their own MetaData: the table holds no tenant data, and every table of `metadata` is a team or tenant table.
heartbeat_metadata = sa.MetaData()
documents_heartbeats = heartbeats_table(heartbeat_metadata, "documents_heartbeats")


def heartbeats(engine: AsyncEngine) -> DbHeartbeats:
    """The heartbeat store every documents process writes to, as the system role."""
    return DbHeartbeats(engine, documents_heartbeats, role=SYSTEM_ROLE)
