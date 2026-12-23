"""Load system prompt and few-shot overrides from $ALP_HOME.

LLM-guided spec search proposes edits that get written to disk by appliers.
This module lets agents pick those overrides up at runtime:

- System prompts: ``$ALP_HOME/agents/{name}/system_prompt.md``
- Few-shot exemplars: ``$ALP_HOME/agents/{name}/few_shot.json``

Override files are templates — they may contain ``{tool_descriptions}`` and
other format placeholders that the agent fills in via ``.format()``, exactly
like the hardcoded constants.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from alp.core.paths import get_config_dir

logger = logging.getLogger(__name__)


def _alp_home() -> Path:
    """Resolve the ALP root, honoring ALP_HOME / XDG_DATA_HOME."""
    return get_config_dir()


def load_system_prompt_override(agent_name: str) -> str | None:
    """Return the override prompt for *agent_name*, or ``None``.

    Looks for ``$ALP_HOME/agents/<agent_name>/system_prompt.md``.
    ``ALP_HOME`` defaults to ``~/.alp`` when unset.
    """
    home = _alp_home()
    prompt_path = home / "agents" / agent_name / "system_prompt.md"
    if not prompt_path.exists():
        return None
    try:
        content = prompt_path.read_text(encoding="utf-8")
        logger.info(
            "Loaded system prompt override for %s from %s", agent_name, prompt_path
        )
        return content
    except Exception:
        logger.warning(
            "Failed to read system prompt override at %s", prompt_path, exc_info=True
        )
        return None


def configured_system_prompt(config: Any) -> str:
    """The system prompt that ``[agent]`` sets, or ``""`` without one.

    ``system_prompt`` wins over ``system_prompt_path``. A relative path starts
    at the directory of the loaded config file.
    """
    inline = config.agent.system_prompt or ""
    if inline.strip():
        return inline
    configured_path = (config.agent.system_prompt_path or "").strip()
    if not configured_path:
        return ""
    prompt_path = config._config_dir / Path(configured_path).expanduser()
    try:
        return prompt_path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning(
            "Ignoring [agent] system_prompt_path, cannot read %s: %s",
            prompt_path,
            exc,
        )
        return ""


def load_few_shot_exemplars(
    agent_name: str,
) -> list[dict[str, Any]]:
    """Return few-shot exemplars for *agent_name*, or empty list.

    Looks for ``$ALP_HOME/agents/<agent_name>/few_shot.json``.
    Expected format: ``[{"input": "Q", "output": "A"}, ...]``.
    """
    home = _alp_home()
    fs_path = home / "agents" / agent_name / "few_shot.json"
    if not fs_path.exists():
        return []
    try:
        data = json.loads(fs_path.read_text(encoding="utf-8"))
        if not isinstance(data, list):
            logger.warning("few_shot.json for %s is not a list", agent_name)
            return []
        logger.info(
            "Loaded %d few-shot exemplars for %s from %s",
            len(data),
            agent_name,
            fs_path,
        )
        return data
    except Exception:
        logger.warning(
            "Failed to read few-shot exemplars at %s",
            fs_path,
            exc_info=True,
        )
        return []
