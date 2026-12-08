"""Skill type definitions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class SkillStep:
    """A single step in a skill pipeline."""

    tool_name: str = ""
    skill_name: str = ""  # invoke another skill instead of a tool
    arguments_template: str = "{}"  # Jinja2-style template
    output_key: str = ""  # Key to store result in context


@dataclass(slots=True)
class SkillManifest:
    """Manifest describing a reusable skill."""

    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    steps: list[SkillStep] = field(default_factory=list)
    required_capabilities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    depends: list[str] = field(default_factory=list)
    user_invocable: bool = True
    disable_model_invocation: bool = False
    markdown_content: str = ""  # loaded from SKILL.md
    skill_dir: str = ""  # absolute folder of a skill package; empty for flat TOML
    # Tools the skill may use (the spec's ``allowed-tools``). Empty: no limit
    # beyond the agent's own toolkit.
    allowed_tools: list[str] = field(default_factory=list)
    # Stable package ID (``alp.skills.requirements.skill_id``), set by the
    # loader that knows where the package came from.
    package_id: str = ""


__all__ = ["SkillManifest", "SkillStep"]
