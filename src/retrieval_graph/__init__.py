"""Load application roles independently while preserving legacy graph exports."""

import sys
from importlib import import_module
from types import ModuleType

__all__ = ["graph", "index_graph"]


class _GraphExports(ModuleType):
    """Resolve compiled graphs only when a caller requests the old package API.

    A submodule import assigns its module to the parent package. Intercepting
    these two reads preserves the original compiled-graph exports regardless
    of import order; importlib.import_module still returns the actual module.
    """

    def __getattribute__(self, name):
        if name in ("graph", "index_graph"):
            return import_module("retrieval_graph." + name).graph
        return super().__getattribute__(name)


sys.modules[__name__].__class__ = _GraphExports
