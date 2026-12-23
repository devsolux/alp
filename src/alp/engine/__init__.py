"""Inference Engine primitive — LLM runtime management."""

from __future__ import annotations

import importlib
import logging

# Import engine modules to trigger @EngineRegistry.register() decorators
import alp.engine.nim  # noqa: F401
import alp.engine.ollama  # noqa: F401
import alp.engine.openai_compat_engines  # noqa: F401
from alp.engine._base import (
    EngineConnectionError,
    EngineContextLengthError,
    InferenceEngine,
    looks_like_context_length_error,
    messages_to_dicts,
)
from alp.engine._discovery import discover_engines, discover_models, get_engine
from alp.engine._sampling import configured_sampling
from alp.engine._stubs import ModelListUnavailable

logger = logging.getLogger(__name__)


def _register_optional_engines() -> None:
    """Register available optional engines and retain import diagnostics."""

    # OSError is caught alongside ImportError for apple_fm: its Swift bindings
    # load at import time and raise OSError, not ImportError, on a host whose
    # macOS or Xcode is too old. Letting that escape would take down every
    # other engine too.
    for optional in ("cloud", "litellm", "gemma_cpp", "apple_fm"):
        try:
            importlib.import_module(f".{optional}", __name__)
        except (ImportError, OSError) as exc:
            logger.debug("Optional engine %r unavailable: %s", optional, exc)


# Optional engines — only register if their SDK deps are present
_register_optional_engines()

__all__ = [
    "EngineConnectionError",
    "EngineContextLengthError",
    "InferenceEngine",
    "ModelListUnavailable",
    "configured_sampling",
    "discover_engines",
    "discover_models",
    "get_engine",
    "looks_like_context_length_error",
    "messages_to_dicts",
]
