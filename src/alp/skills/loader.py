"""Skill loader: read one skill manifest from TOML, SKILL.md or a package folder.

:class:`alp.skills.packages.SkillPackageService` decides which folders are
packages and where their provenance comes from; this module only parses.
"""

from __future__ import annotations

import dataclasses
import tomllib
from pathlib import Path

import yaml

from alp.skills.types import SkillManifest, SkillStep


def load_skill(path: str | Path) -> SkillManifest:
    """Load a skill manifest from a TOML file.

    Expected format:
    ```toml
    [skill]
    name = "research_and_summarize"
    version = "0.1.0"
    description = "Search web and summarize results"
    author = "alp"
    required_capabilities = ["network:fetch"]

    [[skill.steps]]
    tool_name = "web_search"
    arguments_template = '{"query": "{query}"}'
    output_key = "search_results"

    [[skill.steps]]
    tool_name = "think"
    arguments_template = '{"thought": "Summarize: {search_results}"}'
    output_key = "summary"
    ```
    """
    path = Path(path)
    with open(path, "rb") as fh:
        data = tomllib.load(fh)

    skill_data = data.get("skill", {})

    steps = []
    for step_data in skill_data.get("steps", []):
        steps.append(
            SkillStep(
                tool_name=step_data.get("tool_name", ""),
                skill_name=step_data.get("skill_name", ""),
                arguments_template=step_data.get("arguments_template", "{}"),
                output_key=step_data.get("output_key", ""),
            )
        )

    return SkillManifest(
        name=skill_data.get("name", path.stem),
        version=skill_data.get("version", "0.1.0"),
        description=skill_data.get("description", ""),
        author=skill_data.get("author", ""),
        steps=steps,
        required_capabilities=skill_data.get("required_capabilities", []),
        metadata=skill_data.get("metadata", {}),
        tags=skill_data.get("tags", []),
        depends=skill_data.get("depends", []),
        user_invocable=skill_data.get("user_invocable", True),
        disable_model_invocation=skill_data.get("disable_model_invocation", False),
        allowed_tools=_toml_allowed_tools(skill_data),
    )


def _toml_allowed_tools(skill_data: dict) -> list[str]:
    """``allowed_tools`` (or the spec spelling ``allowed-tools``) of a TOML skill."""
    from alp.skills.parser import _allowed_tools

    raw = skill_data.get("allowed_tools", skill_data.get("allowed-tools"))
    return _allowed_tools(raw)


def split_skill_markdown(path: Path) -> tuple[str, str]:
    """Split a SKILL.md file into (YAML frontmatter text, markdown body)."""
    raw = path.read_text(encoding="utf-8")
    if raw.startswith("---"):
        rest = raw[3:].removeprefix("\n")
        end_idx = rest.find("\n---")
        if end_idx != -1:
            return rest[:end_idx], rest[end_idx + 4 :].removeprefix("\n")
    return "", raw


def parse_frontmatter_yaml(text: str) -> dict:
    """The frontmatter mapping in *text*. Raises :class:`SkillParseError`."""
    from alp.skills.parser import SkillParseError

    try:
        frontmatter = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        # The frontmatter starts on the second line of the file.
        detail = f"{exc.problem} (line {mark.line + 2})" if mark else str(exc)
        raise SkillParseError(f"The frontmatter is not valid YAML: {detail}") from exc
    if frontmatter is None:
        return {}
    if not isinstance(frontmatter, dict):
        raise SkillParseError("The frontmatter must be a YAML mapping")
    return frontmatter


def load_skill_markdown(path: str | Path) -> SkillManifest:
    """Load a skill manifest from a SKILL.md file via SkillParser.

    Parses YAML frontmatter (between ``---`` delimiters) and the markdown
    body, then runs them through :class:`SkillParser` for strict validation
    (agentskills.io: ``name`` and ``description`` are required) and tolerant
    field mapping.

    Raises:
        SkillParseError: If the frontmatter does not satisfy the spec.
    """
    from alp.skills.parser import SkillParser

    frontmatter, markdown_content = split_skill_markdown(Path(path))
    return SkillParser().parse_frontmatter(
        parse_frontmatter_yaml(frontmatter), markdown_content=markdown_content
    )


def load_skill_directory(path: str | Path) -> SkillManifest:
    """Load a skill from a directory containing ``skill.toml`` and/or ``SKILL.md``.

    - If only ``skill.toml`` is present the manifest is loaded from TOML.
    - If only ``SKILL.md`` is present the manifest is loaded from markdown.
    - If both are present the TOML manifest takes precedence for structured
      fields and ``markdown_content`` is merged in from the markdown file.
    - If neither is present a ``FileNotFoundError`` is raised.
    """
    path = Path(path)
    toml_path = path / "skill.toml"
    md_path = path / "SKILL.md"

    has_toml = toml_path.exists()
    has_md = md_path.exists()

    if not has_toml and not has_md:
        raise FileNotFoundError(
            f"No skill.toml or SKILL.md found in directory '{path}'"
        )

    if has_toml:
        manifest = load_skill(toml_path)
        if has_md:
            # skill.toml is authoritative for every structured field, so only
            # the markdown body is taken from SKILL.md.
            _, markdown_content = split_skill_markdown(md_path)
            manifest = dataclasses.replace(manifest, markdown_content=markdown_content)
    else:
        # Only markdown present
        manifest = load_skill_markdown(md_path)

    manifest.skill_dir = str(path.expanduser().resolve())
    return manifest


__all__ = [
    "load_skill",
    "load_skill_markdown",
    "load_skill_directory",
]
