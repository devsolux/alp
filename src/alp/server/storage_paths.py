"""Where the server's databases live, following the app's configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _configured_path(config: Any, section: str, filename: str) -> Path:
    # ``DEFAULT_CONFIG_DIR`` is fixed when ``alp.core.config`` is imported, so
    # it cannot honor a later ``ALP_HOME``. The running app's config decides;
    # an app without one uses the current ALP directory.
    configured = getattr(getattr(config, section, None), "db_path", None)
    if configured:
        return Path(configured).expanduser()

    from alp.core.paths import get_config_dir

    return get_config_dir() / filename


def telemetry_db_path(config: Any) -> Path:
    """Return the telemetry database of *config* (``[telemetry] db_path``)."""
    return _configured_path(config, "telemetry", "telemetry.db")


def traces_db_path(config: Any) -> Path:
    """Return the trace database of *config* (``[traces] db_path``)."""
    return _configured_path(config, "traces", "traces.db")


def sessions_db_path(config: Any) -> Path:
    """Return the session database of *config* (``[sessions] db_path``)."""
    return _configured_path(config, "sessions", "sessions.db")


__all__ = ["sessions_db_path", "telemetry_db_path", "traces_db_path"]
