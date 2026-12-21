"""Implementation helper for legacy flat ``src`` module names."""

from __future__ import annotations

import importlib
import sys


def alias(canonical: str, name: str):
    try:
        module = importlib.import_module(canonical)
    except ModuleNotFoundError as error:
        if not name.startswith("src.") or error.name != canonical.split(".")[0]:
            raise
        module = importlib.import_module("src." + canonical)
        sys.modules.setdefault(canonical, module)
    sys.modules[name] = module
    return module
