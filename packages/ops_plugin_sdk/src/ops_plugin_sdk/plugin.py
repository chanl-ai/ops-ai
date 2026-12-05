"""A plugin package's entry point object, and the `@tool` mark re-exported from the ops-ai SDK.

A package names its plugin in `[project.entry-points."ops_ai.plugins"]` as `name = "package:plugin"`, where
`plugin = Plugin.beside(__file__)` reads the `plugin.yaml` next to the package's `__init__.py`."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The one decorator, kept in the SDK so an uploaded code tool and a plugin tool share it.
from ops_ai._tools import MARK, tool

from .manifest import Manifest, read

__all__ = ["MARK", "Plugin", "tool"]


@dataclass
class Plugin:
    manifest: Manifest
    root: Path
    _functions: dict[str, Callable[..., Any]] = field(default_factory=dict[str, Callable[..., Any]])

    @classmethod
    def beside(cls, init_file: str) -> Plugin:
        root = Path(init_file).resolve().parent
        return cls(read(root / "plugin.yaml"), root)

    def function(self, tool_name: str) -> Callable[..., Any]:
        """The Python function behind a tool, imported on first use."""
        if tool_name not in self._functions:
            t = self.manifest.tool(tool_name)
            if t is None or t.function is None:
                raise KeyError(f"{self.manifest.id} has no Python tool {tool_name}")
            module, _, name = t.function.partition(":")
            self._functions[tool_name] = getattr(importlib.import_module(module), name)
        return self._functions[tool_name]
