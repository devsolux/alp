"""What may be shown of an agent's channel binding."""

from __future__ import annotations

import re
from typing import Any

# Keys of a binding's config that hold a credential.
_SECRET_CONFIG_KEY = re.compile(
    r"token|secret|password|credential|webhook_url|(api|private|access)_?key$",
    re.IGNORECASE,
)


def public_binding(binding: dict[str, Any]) -> dict[str, Any]:
    """*binding* for a response or the terminal: its credentials are only named."""
    config = binding.get("config") or {}
    secrets = {key for key in config if _SECRET_CONFIG_KEY.search(key)}
    return {
        **binding,
        "config": {k: v for k, v in config.items() if k not in secrets},
        "secrets_set": sorted(key for key in secrets if config[key]),
    }


__all__ = ["public_binding"]
