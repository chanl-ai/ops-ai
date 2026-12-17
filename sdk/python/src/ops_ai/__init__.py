"""The Ops AI SDK for Python. `OpsAI` and `AsyncOpsAI` call the platform's public API with the credential they are
given (an API key, a person's sign-in, or the login `opsai login` saved), acting in one team; docs:
https://opsai.chanl.ai/docs/sdk/python"""

from ._agents import Agent, AsyncAgent, Reply
from ._client import AsyncOpsAI, OpsAI
from ._config import Config
from ._tools import ToolRefused, tool
from ._workflows import WorkflowCheck
from .errors import (
    AmbiguousName,
    BadRequest,
    Conflict,
    EvalGateFailed,
    Forbidden,
    MissingCredential,
    NotFound,
    OpsError,
    PublishBlocked,
    RateLimited,
    RunFailed,
    ServerError,
    StaleBase,
    Unauthorized,
    UseSpec,
)
from .frames import UnknownFrame, read_frame, read_frames

__all__ = [
    "Agent",
    "AmbiguousName",
    "AsyncAgent",
    "AsyncOpsAI",
    "BadRequest",
    "Config",
    "Conflict",
    "EvalGateFailed",
    "Forbidden",
    "MissingCredential",
    "NotFound",
    "OpsAI",
    "OpsError",
    "PublishBlocked",
    "RateLimited",
    "Reply",
    "RunFailed",
    "ServerError",
    "StaleBase",
    "ToolRefused",
    "Unauthorized",
    "UnknownFrame",
    "UseSpec",
    "WorkflowCheck",
    "read_frame",
    "read_frames",
    "tool",
]
__version__ = "1.3.0"
