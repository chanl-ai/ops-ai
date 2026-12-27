# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 chanl-ai
"""The documents service's job loop: `ops_store.job_runner` under this service's process names, and models-service's
busy answer as the runner's `Busy`."""

from __future__ import annotations

from dataclasses import dataclass

from ops_service_kit.model_calls import ModelCallError
from ops_store import job_runner
from ops_store.job_runner import BUSY_WAIT_S, LEASE_S, SLOTS, Busy, Handler

# models-service's answer when a model or provider is busy. A spent budget is a 429 too, with its own code; it waits
# for a reset no retry gets past, so it is not busy.
BUSY_STATUS = 429
BUSY_CODES = frozenset({"rate_limited", "provider_rate_limited"})
# The process every reading, extraction and type test reports under on /health/background.
PROCESS = "document_reading"
# The claim loop of each server, judged per server on /health/background.
JOBS_PROCESS = "document_jobs"
# How long a job waits after each try that ended on an unexpected error: long enough together to outlast a restart of
# files-service or the database.
RETRY_S = (30.0, 120.0)


def busy(e: ModelCallError) -> Busy | None:
    """The Busy a job handler raises for models-service's busy answer (429, rate_limited or provider_rate_limited);
    None for any other refusal, which is the handler's to settle."""
    return Busy(e.retry_after) if e.status == BUSY_STATUS and e.code in BUSY_CODES else None


def worker_name() -> str:
    """A name no other runner holds, in this process or another."""
    return job_runner.worker_name("documents")


@dataclass
class JobRunner(job_runner.JobRunner):
    process: str = PROCESS
    jobs_process: str = JOBS_PROCESS
    retry_s: tuple[float, ...] = RETRY_S


__all__ = [
    "BUSY_STATUS", "BUSY_WAIT_S", "LEASE_S", "PROCESS", "SLOTS", "Busy", "Handler", "JobRunner", "busy", "worker_name",
]  # fmt: skip
