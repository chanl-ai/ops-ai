"""The Ops AI SDK for Python. `OpsAI` and `AsyncOpsAI` call the platform's public API with an API key, acting in one
team; docs: https://opsai.chanl.ai/docs/sdk/python"""

from ._client import AsyncOpsAI, OpsAI
from ._config import Config
from ._workflows import WorkflowCheck
from .errors import (
    BadRequest,
    Conflict,
    EvalGateFailed,
    Forbidden,
    NotFound,
    OpsError,
    PublishBlocked,
    RateLimited,
    RunFailed,
    ServerError,
    StaleBase,
    Unauthorized,
)
from .frames import UnknownFrame, read_frame, read_frames

__all__ = [
    "AsyncOpsAI",
    "BadRequest",
    "Config",
    "Conflict",
    "EvalGateFailed",
    "Forbidden",
    "NotFound",
    "OpsAI",
    "OpsError",
    "PublishBlocked",
    "RateLimited",
    "RunFailed",
    "ServerError",
    "StaleBase",
    "Unauthorized",
    "UnknownFrame",
    "WorkflowCheck",
    "read_frame",
    "read_frames",
]
__version__ = "1.2.1"
