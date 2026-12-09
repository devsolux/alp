"""Check for newer ALP releases: the repository's ``v*`` tags on GitHub.

ALP is not published to PyPI (the ``alp`` name there belongs to another
project); the installer clones a release tag, so the tags are the releases.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

from alp.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_CACHE_PATH = get_config_dir() / "version-check.json"
_CACHE_TTL = 86400  # 24 hours
# Every tag under refs/tags/v in one answer (no paging); desktop-v* tags are the
# desktop app's and never match.
_TAGS_API = "https://api.github.com/repos/devsolux/alp/git/matching-refs/tags/v"
_TAG_PREFIX = "refs/tags/v"


def _config_path() -> Path:
    """Resolve the config path, honoring ``ALP_CONFIG`` like core.config."""
    override = os.environ.get("ALP_CONFIG")
    if override:
        return Path(override).expanduser()
    return get_config_dir() / "config.toml"


# Commands that surface the "new version available" nudge. We deliberately
# cast a wide net for interactive commands (anything a human runs at a
# terminal and would benefit from knowing about an update), and skip
# automation-facing ones (``_bootstrap``, ``daemon``, ``host``) so we
# don't add noise to background processes or CI.
_CHECK_COMMANDS = {
    "ask",
    "chat",
    "serve",
    "doctor",
    "init",
    "quickstart",
    "model",
    "agents",
    "skill",
    "memory",
    "bench",
    "telemetry",
    "config",
    "eval",
    "optimize",
}

# Environment opt-outs (any truthy value disables the check):
# - ``ALP_NO_UPDATE_CHECK=1`` — project-specific
# - ``CI=true`` — set by every major CI provider, suppresses by default
_OPT_OUT_ENV_VARS = ("ALP_NO_UPDATE_CHECK",)


def _check_disabled() -> bool:
    """Return True when the user has opted out of update checks."""
    for name in _OPT_OUT_ENV_VARS:
        raw = os.environ.get(name, "")
        if raw and raw.strip().lower() not in ("", "0", "false", "no", "off"):
            return True
    # CI defaults to skipping. Users in CI can override with
    # ``ALP_NO_UPDATE_CHECK=0`` if they want the nudge anyway.
    if os.environ.get("CI", "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    return _config_disabled()


def _config_disabled() -> bool:
    """Return True if config.toml has ``[updates] auto_update = false``.

    On a malformed config we conservatively return ``True`` — if the user
    tried to express an opt-out and the file has a typo, we should not
    silently flip back to auto-checking against their intent.
    """
    path = _config_path()
    if not path.exists():
        return False
    import tomllib

    try:
        with open(path, "rb") as f:
            config = tomllib.load(f)
    except OSError as exc:
        logger.debug("config read failed: %s", exc)
        return False
    except tomllib.TOMLDecodeError as exc:
        logger.debug("config malformed at %s: %s — treating as opt-out", path, exc)
        return True
    return not config.get("updates", {}).get("auto_update", True)


def check_for_updates(command_name: str) -> None:
    """Print a message if a newer version is available. Best-effort, never raises.

    Honors ``ALP_NO_UPDATE_CHECK=1`` and ``CI=true`` — any
    truthy value (``1``, ``true``, ``yes``, ``on``) disables both the
    release lookup and the notice. See ``_check_disabled`` for the full list.
    """
    if command_name not in _CHECK_COMMANDS:
        return
    if _check_disabled():
        return
    try:
        _do_check()
    except Exception:
        pass


def _do_check() -> None:
    import alp

    current = alp.__version__
    # A source-build placeholder is not an old release. Comparing it with a tag
    # creates a permanent upgrade prompt even when Git is already up to date.
    if "unknown" in current.lower():
        return
    latest = _get_latest_version(current)
    if latest is None:
        return

    from packaging.version import InvalidVersion, Version

    try:
        if Version(latest) > Version(current):
            from alp.cli._install_detect import detect_install

            info = detect_install()
            cmd = info.upgrade_command
            alternative = "Or run: alp self-update\n" if info.kind == "uv-tool" else ""
            sys.stderr.write(
                f"\033[33mA new version of ALP is available "
                f"(v{current} → v{latest})\n"
                f"Update: {cmd}\n"
                f"{alternative}\033[0m\n"
            )
    except InvalidVersion:
        pass


def _is_stable(raw: str) -> bool:
    """Return True for a final release: not ``aN``, ``bN``, ``rcN`` or ``.devN``."""
    from packaging.version import InvalidVersion, Version

    try:
        return not Version(raw).is_prerelease
    except InvalidVersion:
        return False


def _get_latest_version(current: str) -> str | None:
    """Return the latest stable release from the cache or GitHub.

    Returns ``None`` on network/parse failures rather than caching a stale
    or empty result. Only stable releases count: users are never nudged to
    a pre-release or a dev build, and a cached value that is not a stable
    release is ignored.
    """
    try:
        if _CACHE_PATH.exists():
            data = json.loads(_CACHE_PATH.read_text())
            last_check = data.get("last_check", 0)
            if time.time() - last_check < _CACHE_TTL:
                cached = data.get("latest_version")
                if not cached:
                    return None
                if _is_stable(cached):
                    return cached
    except Exception:
        pass

    latest = _fetch_latest_stable()
    if not latest:
        return None

    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(
            json.dumps(
                {
                    "last_check": time.time(),
                    "latest_version": latest,
                    "current_version": current,
                }
            )
        )
    except Exception:
        pass

    return latest


def _fetch_latest_stable() -> str | None:
    """Ask GitHub for the release tags and return the highest stable one, or ``None``.

    Pre-releases and dev builds (``v1.0.1.dev3``) never count, even when there
    is nothing else yet. Without ``packaging`` no version can be compared, so
    nothing is fetched. The request carries no token, cookie or identifier.
    """
    try:
        from packaging.version import InvalidVersion, Version
    except ImportError:
        return None

    try:
        import urllib.request

        request = urllib.request.Request(
            _TAGS_API,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "alp-update-check",
            },
        )
        # nosemgrep: dynamic-urllib-use-detected -- constant https GitHub URL
        with urllib.request.urlopen(request, timeout=3) as resp:
            data = json.loads(resp.read())
    except Exception as exc:
        logger.debug("release lookup failed: %s", exc)
        return None

    if not isinstance(data, list):
        return None
    stable: list[Version] = []
    for entry in data:
        ref = entry.get("ref") if isinstance(entry, dict) else None
        if not isinstance(ref, str) or not ref.startswith(_TAG_PREFIX):
            continue
        try:
            v = Version(ref[len(_TAG_PREFIX) :])
        except InvalidVersion:
            continue
        if not v.is_prerelease:
            stable.append(v)
    return str(max(stable)) if stable else None
