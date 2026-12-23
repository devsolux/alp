"""Tests for SkillTool v2 — parameter extraction and markdown support."""

from __future__ import annotations

from alp.core.types import ToolResult
from alp.skills.executor import SkillExecutor
from alp.skills.tool_adapter import SkillTool
from alp.skills.types import SkillManifest, SkillStep
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec


class EchoTool(BaseTool):
    tool_id = "echo"

    @property
    def spec(self):
        return ToolSpec(name="echo", description="Echo input")

    def execute(self, **params):
        return ToolResult(
            tool_name="echo", content=params.get("text", ""), success=True
        )


def _make_executor(*extra_tools):
    tools = [EchoTool(), *extra_tools]
    tool_executor = ToolExecutor(tools)
    return SkillExecutor(tool_executor)


class TestParameterExtraction:
    def test_pipeline_params_extracted(self):
        """Placeholders in arguments_template become input params."""
        manifest = SkillManifest(
            name="pipe_skill",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{query}"}',
                    output_key="echoed",
                )
            ],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        props = skill_tool.spec.parameters.get("properties", {})
        assert "query" in props

    def test_output_keys_not_exposed_as_params(self):
        """output_key values from prior steps are not exposed as input params."""
        manifest = SkillManifest(
            name="chain_skill",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "hello"}',
                    output_key="echoed",
                ),
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{echoed}"}',
                    output_key="result",
                ),
            ],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        props = skill_tool.spec.parameters.get("properties", {})
        # "echoed" is produced by step 1, so it should NOT be an input param
        assert "echoed" not in props

    def test_instruction_only_skill_gets_task_param(self):
        """Skills with no steps (markdown-only) expose an optional 'task' param."""
        manifest = SkillManifest(
            name="md_only",
            markdown_content="When asked to research, follow these steps...",
            steps=[],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        props = skill_tool.spec.parameters.get("properties", {})
        assert "task" in props

    def test_no_extra_params_for_pipeline_skill(self):
        """Pipeline skills don't get a spurious 'task' param."""
        manifest = SkillManifest(
            name="echo_skill",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{msg}"}',
                    output_key="out",
                )
            ],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        props = skill_tool.spec.parameters.get("properties", {})
        assert "msg" in props
        assert "task" not in props

    def test_multiple_placeholders_across_steps(self):
        """Multiple distinct placeholders across steps are all exposed."""
        manifest = SkillManifest(
            name="multi_param",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{first}"}',
                    output_key="out1",
                ),
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{second}"}',
                    output_key="out2",
                ),
            ],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        props = skill_tool.spec.parameters.get("properties", {})
        assert "first" in props
        assert "second" in props


class TestMarkdownReturn:
    def test_instruction_only_returns_markdown(self):
        """Instruction-only skill (no steps) returns markdown_content as result."""
        manifest = SkillManifest(
            name="md_skill",
            markdown_content="## Instructions\nDo the thing.",
            steps=[],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        result = skill_tool.execute(task="some task")
        assert result.success
        assert "## Instructions" in result.content

    def test_instruction_only_no_task_param_still_works(self):
        """Instruction-only skill works even without task param."""
        manifest = SkillManifest(
            name="md_skill2",
            markdown_content="Follow these instructions.",
            steps=[],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        result = skill_tool.execute()
        assert result.success
        assert "Follow these instructions." in result.content

    def test_hybrid_returns_pipeline_result_and_markdown(self):
        """Hybrid skill (steps + markdown) returns both pipeline output and markdown."""
        manifest = SkillManifest(
            name="hybrid_skill",
            markdown_content="## Guidance\nExtra context.",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{input}"}',
                    output_key="result",
                )
            ],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        result = skill_tool.execute(input="hello world")
        assert result.success
        # Pipeline output is present
        assert "hello world" in result.content
        # Markdown is appended
        assert "## Guidance" in result.content

    def test_pipeline_failure_is_propagated(self):
        """If the pipeline fails, the ToolResult is not successful."""
        manifest = SkillManifest(
            name="broken_skill",
            steps=[
                SkillStep(tool_name="nonexistent_tool", output_key="x"),
            ],
        )
        skill_tool = SkillTool(manifest, _make_executor())
        result = skill_tool.execute()
        assert not result.success

    def test_tool_id_uses_skill_prefix(self):
        """tool_id is prefixed with 'skill_'."""
        manifest = SkillManifest(name="my_skill", steps=[])
        skill_tool = SkillTool(manifest, _make_executor())
        assert skill_tool.tool_id == "skill_my_skill"

    def test_spec_name_uses_skill_prefix(self):
        """spec.name is prefixed with 'skill_'."""
        manifest = SkillManifest(name="another_skill", steps=[])
        skill_tool = SkillTool(manifest, _make_executor())
        assert skill_tool.spec.name == "skill_another_skill"

    def test_spec_category_is_skill(self):
        """spec.category is always 'skill'."""
        manifest = SkillManifest(name="cat_skill", steps=[])
        skill_tool = SkillTool(manifest, _make_executor())
        assert skill_tool.spec.category == "skill"

    def test_skill_manager_kwarg_accepted(self):
        """Constructor accepts optional skill_manager keyword argument."""
        manifest = SkillManifest(name="mgr_skill", steps=[])
        # Should not raise
        skill_tool = SkillTool(manifest, _make_executor(), skill_manager=None)
        assert skill_tool.tool_id == "skill_mgr_skill"


def _write_skill(folder, *extra_files):
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: helper\ndescription: Helps.\n---\n\nSee references/guide.md.\n"
    )
    (folder / ".source").write_text('source = "github:helper"\n')
    for relative in extra_files:
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("details")


class TestSkillFolderNote:
    """Regression: the agent got relative references/ links but no folder."""

    def test_loaded_skill_records_its_folder(self, tmp_path):
        from alp.skills.loader import load_skill_directory

        _write_skill(tmp_path / "helper")
        manifest = load_skill_directory(tmp_path / "helper")
        assert manifest.skill_dir == str((tmp_path / "helper").resolve())

    def test_folder_with_supporting_files_is_named(self, tmp_path):
        from alp.skills.loader import load_skill_directory

        folder = tmp_path / "helper"
        _write_skill(folder, "references/guide.md")
        result = SkillTool(load_skill_directory(folder), _make_executor()).execute()

        assert result.success
        note, _, body = result.content.partition("\n\n")
        assert note.startswith(f"Skill folder: {folder.resolve()}\n")
        assert "file_read" in note
        assert body.strip() == "See references/guide.md."

    def test_folder_without_supporting_files_is_not_named(self, tmp_path):
        from alp.skills.loader import load_skill_directory

        _write_skill(tmp_path / "helper")
        manifest = load_skill_directory(tmp_path / "helper")
        result = SkillTool(manifest, _make_executor()).execute()
        assert result.content.strip() == "See references/guide.md."

    def test_missing_folder_is_not_named(self, tmp_path):
        manifest = SkillManifest(
            name="gone",
            markdown_content="Body.",
            skill_dir=str(tmp_path / "removed"),
        )
        assert SkillTool(manifest, _make_executor()).execute().content == "Body."


class SlowTool(BaseTool):
    """A tool that declares its own time limit."""

    def __init__(self, name, seconds):
        self._name = name
        self._seconds = seconds

    @property
    def spec(self):
        return ToolSpec(name=self._name, description="", timeout_seconds=self._seconds)

    def execute(self, **params):
        return ToolResult(tool_name=self._name, content="done", success=True)


class TestTimeLimit:
    """Regression: every skill was cut after 30 seconds."""

    @staticmethod
    def _limit(*steps, tools=()):
        manifest = SkillManifest(name="s", steps=list(steps))
        return SkillTool(manifest, _make_executor(*tools)).spec.timeout_seconds

    def test_the_steps_limits_add_up(self):
        tools = (SlowTool("slow", 120.0), SlowTool("quick", 5.0))
        steps = [SkillStep(tool_name=name) for name in ("slow", "quick", "slow")]
        assert self._limit(*steps, tools=tools) == 245.0

    def test_it_never_goes_below_the_default(self):
        tools = (SlowTool("quick", 5.0),)
        assert self._limit(SkillStep(tool_name="quick"), tools=tools) == 30.0
        assert self._limit() == 30.0

    def test_it_has_a_cap(self):
        tools = (SlowTool("slow", 600.0),)
        steps = [SkillStep(tool_name="slow")] * 5
        assert self._limit(*steps, tools=tools) == 900.0

    def test_a_nested_skill_may_use_the_whole_limit(self):
        assert self._limit(SkillStep(skill_name="other")) == 900.0
