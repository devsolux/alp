"""Tests for bundled skill TOML files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from alp.skills.executor import SkillExecutor
from alp.skills.loader import load_skill
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.catalog import builtin_tools

# Resolve the skills/builtin/ directory relative to the project root.
BUILTIN_DIR = Path(__file__).resolve().parents[2] / "src" / "alp" / "skills" / "data"

# Collect all TOML files once so parametrized IDs are readable.
_toml_files = sorted(BUILTIN_DIR.glob("*.toml")) if BUILTIN_DIR.is_dir() else []


def _load_all():
    """Load every bundled skill manifest.

    Returns a list of (path, manifest) tuples.
    """
    results = []
    for toml_path in _toml_files:
        manifest = load_skill(toml_path)
        results.append((toml_path, manifest))
    return results


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestBundledSkillsLoad:
    """Verify every TOML in skills/builtin/ can be loaded without errors."""

    @pytest.mark.parametrize(
        "toml_path",
        _toml_files,
        ids=[p.stem for p in _toml_files],
    )
    def test_all_bundled_skills_load(self, toml_path: Path):
        manifest = load_skill(toml_path)
        assert manifest is not None


class TestBundledSkillsHaveName:
    """Every bundled skill must declare a non-empty name."""

    @pytest.mark.parametrize(
        "toml_path",
        _toml_files,
        ids=[p.stem for p in _toml_files],
    )
    def test_all_skills_have_name(self, toml_path: Path):
        manifest = load_skill(toml_path)
        assert manifest.name, f"{toml_path.name} has an empty name"
        assert len(manifest.name) > 0


class TestBundledSkillsHaveSteps:
    """Every bundled skill must have at least one step."""

    @pytest.mark.parametrize(
        "toml_path",
        _toml_files,
        ids=[p.stem for p in _toml_files],
    )
    def test_all_skills_have_steps(self, toml_path: Path):
        manifest = load_skill(toml_path)
        assert len(manifest.steps) >= 1, f"{toml_path.name} has no steps"


@pytest.fixture(scope="module")
def tool_specs() -> dict[str, ToolSpec]:
    """The specs of the real tools, by name."""
    builtin_tools()  # imports the modules of every built-in tool

    def concrete(cls: type[BaseTool]):
        for sub in cls.__subclasses__():
            if sub.__module__.startswith("alp.tools."):
                yield sub
            yield from concrete(sub)

    specs = {}
    for cls in concrete(BaseTool):
        try:
            spec = cls().spec
        except TypeError:
            continue  # abstract, or an adapter that wraps something else
        specs[spec.name] = spec
    return specs


class TestStepsMatchTheTools:
    """Every step must be a call its tool accepts.

    Regression: four skills named a tool or an argument that does not exist.
    """

    @pytest.mark.parametrize(
        "toml_path",
        _toml_files,
        ids=[p.stem for p in _toml_files],
    )
    def test_steps_match_the_tool_specs(self, toml_path: Path, tool_specs):
        for i, step in enumerate(load_skill(toml_path).steps):
            where = f"{toml_path.name} step {i}"
            assert step.tool_name in tool_specs, f"{where}: no tool {step.tool_name}"
            schema = tool_specs[step.tool_name].parameters
            args = json.loads(
                SkillExecutor._render_template(step.arguments_template, {})
            )
            unknown = args.keys() - schema.get("properties", {}).keys()
            assert not unknown, f"{where}: {step.tool_name} has no {unknown}"
            missing = set(schema.get("required", [])) - args.keys()
            assert not missing, f"{where}: {step.tool_name} needs {missing}"

    def test_no_step_runs_the_output_of_another(self):
        """Tool output pasted into a command or into code would be executed."""
        for path, manifest in _load_all():
            outputs = [f"{{{s.output_key}}}" for s in manifest.steps if s.output_key]
            for step in manifest.steps:
                if step.tool_name in ("shell_exec", "code_interpreter"):
                    used = [o for o in outputs if o in step.arguments_template]
                    assert not used, f"{path.name}: {step.tool_name} runs {used}"


class TestSkillCount:
    """The builtin directory must contain at least 20 skill files."""

    def test_skill_count(self):
        assert len(_toml_files) >= 20, (
            f"Expected at least 20 bundled skills, found {len(_toml_files)}"
        )


class TestStepsHaveToolNames:
    """Every step in every bundled skill must have a non-empty tool_name."""

    @pytest.mark.parametrize(
        "toml_path",
        _toml_files,
        ids=[p.stem for p in _toml_files],
    )
    def test_steps_have_tool_names(self, toml_path: Path):
        manifest = load_skill(toml_path)
        for i, step in enumerate(manifest.steps):
            assert step.tool_name, f"{toml_path.name} step {i} has empty tool_name"
