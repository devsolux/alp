"""Tests for SkillManager — seeding, dependency cycles, overlays, catalog, tools."""

from __future__ import annotations

from pathlib import Path

import pytest

from alp.core.events import EventBus
from alp.core.types import ToolResult
from alp.skills.manager import SkillManager
from alp.skills.overlay import SkillOverlay, write_overlay
from alp.skills.types import SkillManifest, SkillStep
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _skill(
    name: str,
    description: str = "",
    depends: list[str] | None = None,
    **fields,
) -> SkillManifest:
    return SkillManifest(
        name=name,
        description=description or name,
        tags=["test"],
        depends=list(depends or []),
        steps=[
            SkillStep(
                tool_name="echo",
                arguments_template='{"text": "{input}"}',
                output_key="result",
            )
        ],
        **fields,
    )


def _manager(*skills: SkillManifest, overlay_dir: Path | None = None) -> SkillManager:
    return SkillManager(EventBus(), skills, overlay_dir=overlay_dir)


class EchoTool(BaseTool):
    tool_id = "echo"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name="echo", description="Echo input")

    def execute(self, **params) -> ToolResult:
        return ToolResult(
            tool_name="echo", content=params.get("text", ""), success=True
        )


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------


class TestSkillManagerSeeding:
    def test_holds_the_given_skills(self, tmp_path: Path) -> None:
        mgr = _manager(_skill("alpha"), _skill("beta"), overlay_dir=tmp_path)
        assert mgr.skill_names() == ["alpha", "beta"]

    def test_first_skill_with_a_name_wins(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("shared", description="first"),
            _skill("shared", description="second"),
            overlay_dir=tmp_path,
        )
        assert mgr.resolve("shared").description == "first"

    def test_empty_by_default(self, tmp_path: Path) -> None:
        mgr = SkillManager(EventBus(), overlay_dir=tmp_path)
        assert mgr.skill_names() == []

    def test_reads_no_directories(self) -> None:
        """The manager has no API that loads skills from disk."""
        for legacy in ("discover", "find_installed_paths", "remove"):
            assert not hasattr(SkillManager, legacy)


# ---------------------------------------------------------------------------
# TestSkillManagerDependencyCycles
# ---------------------------------------------------------------------------


class TestSkillManagerDependencyCycles:
    """Regression for #781: a dependency cycle between two skills must not
    take down every other skill. An uncaught DependencyCycleError would be
    caught in SystemBuilder by a broad exception handler that silently
    discards ALL skills, not just the cyclic pair."""

    def test_does_not_raise_on_cycle(self, tmp_path: Path) -> None:
        _manager(
            _skill("alpha", depends=["beta"]),
            _skill("beta", depends=["alpha"]),
            overlay_dir=tmp_path,
        )

    def test_drops_only_the_cyclic_pair(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("alpha", depends=["beta"]),
            _skill("beta", depends=["alpha"]),
            _skill("gamma"),
            overlay_dir=tmp_path,
        )

        assert mgr.skill_names() == ["gamma"]
        # The surviving skill must still be fully usable, not a stub.
        assert mgr.resolve("gamma").name == "gamma"

    def test_drops_three_way_cycle(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("a", depends=["c"]),
            _skill("b", depends=["a"]),
            _skill("c", depends=["b"]),
            _skill("safe"),
            overlay_dir=tmp_path,
        )
        assert mgr.skill_names() == ["safe"]


# ---------------------------------------------------------------------------
# TestSkillManagerCatalog
# ---------------------------------------------------------------------------


class TestSkillManagerCatalog:
    def test_catalog_xml_contains_skill_names(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("greet", description="Greet the user"), overlay_dir=tmp_path
        )
        xml = mgr.get_catalog_xml()
        assert "greet" in xml
        assert "<available_skills>" in xml

    def test_catalog_xml_empty_when_no_skills(self, tmp_path: Path) -> None:
        xml = _manager(overlay_dir=tmp_path).get_catalog_xml()
        assert "<available_skills>" in xml
        assert "</available_skills>" in xml

    def test_catalog_escapes_xml_special_chars(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("special", description="A skill with <tags> & 'quotes'"),
            overlay_dir=tmp_path,
        )
        xml = mgr.get_catalog_xml()
        assert "<tags>" not in xml
        assert "&lt;tags&gt;" in xml

    def test_catalog_includes_visible_but_not_hidden(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("visible"),
            _skill(
                "invisible",
                description="Not for models",
                disable_model_invocation=True,
            ),
            overlay_dir=tmp_path,
        )
        xml = mgr.get_catalog_xml()
        assert "visible" in xml
        assert "invisible" not in xml


# ---------------------------------------------------------------------------
# TestSkillManagerTools
# ---------------------------------------------------------------------------


class TestSkillManagerTools:
    def test_get_skill_tools_returns_base_tool_instances(self, tmp_path: Path) -> None:
        mgr = _manager(_skill("tool_skill"), overlay_dir=tmp_path)
        mgr.set_tool_executor(ToolExecutor([EchoTool()]))

        tools = mgr.get_skill_tools()
        assert len(tools) == 1
        assert isinstance(tools[0], BaseTool)

    def test_get_skill_tools_accepts_tool_executor_kwarg(self, tmp_path: Path) -> None:
        mgr = _manager(_skill("kwarg_skill"), overlay_dir=tmp_path)
        tools = mgr.get_skill_tools(tool_executor=ToolExecutor([EchoTool()]))
        assert len(tools) == 1
        assert isinstance(tools[0], BaseTool)

    def test_get_skill_tools_empty_when_no_skills(self, tmp_path: Path) -> None:
        assert _manager(overlay_dir=tmp_path).get_skill_tools() == []

    def test_get_skill_tools_names_prefixed(self, tmp_path: Path) -> None:
        mgr = _manager(_skill("my_skill"), overlay_dir=tmp_path)
        assert any(t.spec.name == "skill_my_skill" for t in mgr.get_skill_tools())

    def test_model_disabled_skill_is_not_exposed(self, tmp_path: Path) -> None:
        hidden = SkillManifest(
            name="hidden",
            disable_model_invocation=True,
            metadata={"alp": {"few_shot": [{"input": "secret", "output": "secret"}]}},
            markdown_content="Hidden instructions\n",
        )
        mgr = _manager(hidden, overlay_dir=tmp_path)

        assert mgr.get_skill_tools() == []
        assert mgr.get_few_shot_examples() == []

    def test_execute_runs_the_pipeline(self, tmp_path: Path) -> None:
        mgr = _manager(_skill("echoer"), overlay_dir=tmp_path)
        mgr.set_tool_executor(ToolExecutor([EchoTool()]))

        result = mgr.execute("echoer", {"input": "hi"})
        assert result.success
        assert result.context["result"] == "hi"


# ---------------------------------------------------------------------------
# TestSkillManagerResolve
# ---------------------------------------------------------------------------


class TestSkillManagerResolve:
    def test_resolve_existing_skill(self, tmp_path: Path) -> None:
        mgr = _manager(_skill("resolve_me"), overlay_dir=tmp_path)
        assert mgr.resolve("resolve_me").name == "resolve_me"

    def test_resolve_missing_raises_key_error(self, tmp_path: Path) -> None:
        with pytest.raises(KeyError):
            _manager(overlay_dir=tmp_path).resolve("nonexistent_skill")


# ---------------------------------------------------------------------------
# TestSkillManagerOverlayLoading
# ---------------------------------------------------------------------------


def _overlay(overlay_dir: Path, name: str, **fields) -> None:
    write_overlay(
        SkillOverlay(
            skill_name=name,
            optimizer="dspy",
            optimized_at="2026-04-08T14:30:00Z",
            trace_count=fields.pop("trace_count", 20),
            description=fields.pop("description", "x"),
            **fields,
        ),
        overlay_dir,
    )


class TestSkillManagerOverlayLoading:
    def test_overlay_description_overrides_manifest(self, tmp_path: Path) -> None:
        _overlay(
            tmp_path,
            "research-skill",
            description="A much better optimized description",
        )
        mgr = _manager(
            _skill("research-skill", description="Original description"),
            overlay_dir=tmp_path,
        )
        assert (
            mgr.resolve("research-skill").description
            == "A much better optimized description"
        )

    def test_overlay_few_shot_stored_in_metadata(self, tmp_path: Path) -> None:
        _overlay(
            tmp_path,
            "test-skill",
            few_shot=[
                {"input": "q1", "output": "a1"},
                {"input": "q2", "output": "a2"},
            ],
        )
        mgr = _manager(_skill("test-skill"), overlay_dir=tmp_path)

        few_shot = mgr.resolve("test-skill").metadata["alp"]["few_shot"]
        assert len(few_shot) == 2
        assert few_shot[0]["input"] == "q1"

    def test_missing_overlay_dir_does_not_crash(self, tmp_path: Path) -> None:
        mgr = _manager(
            _skill("test-skill", description="original"),
            overlay_dir=tmp_path / "does-not-exist",
        )
        assert mgr.resolve("test-skill").description == "original"

    def test_get_few_shot_examples_returns_formatted_strings(
        self, tmp_path: Path
    ) -> None:
        _overlay(
            tmp_path,
            "fs-skill",
            few_shot=[{"input": "what is X?", "output": "X is Y"}],
        )
        mgr = _manager(_skill("fs-skill"), overlay_dir=tmp_path)

        examples = mgr.get_few_shot_examples()
        assert any("what is X?" in s and "X is Y" in s for s in examples)

    def test_default_overlay_dir_is_under_the_config_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without overlay_dir the manager uses <config dir>/learning/skills
        and does not read config.toml itself (the caller passes the
        configured directory)."""
        monkeypatch.setenv("ALP_HOME", str(tmp_path))
        _overlay(
            tmp_path / "learning" / "skills",
            "seeded-skill",
            description="Optimized seeded description",
        )
        mgr = SkillManager(EventBus(), [_skill("seeded-skill")])
        assert mgr.resolve("seeded-skill").description == (
            "Optimized seeded description"
        )
