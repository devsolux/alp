"""Tests for skill system (Phase 15.2)."""

from __future__ import annotations

import json

import pytest

from alp.core.events import EventBus, EventType
from alp.core.types import ToolResult
from alp.skills.executor import SkillExecutor
from alp.skills.types import SkillManifest, SkillStep
from alp.tools._stubs import BaseTool, ToolExecutor, ToolSpec


class EchoTool(BaseTool):
    """Simple tool that echoes input."""

    tool_id = "echo"

    @property
    def spec(self):
        return ToolSpec(name="echo", description="Echo input")

    def execute(self, **params):
        return ToolResult(
            tool_name="echo",
            content=params.get("text", ""),
            success=True,
        )


class UpperTool(BaseTool):
    """Simple tool that uppercases input."""

    tool_id = "upper"

    @property
    def spec(self):
        return ToolSpec(name="upper", description="Uppercase input")

    def execute(self, **params):
        return ToolResult(
            tool_name="upper",
            content=params.get("text", "").upper(),
            success=True,
        )


class TestSkillManifest:
    def test_create_manifest(self):
        manifest = SkillManifest(
            name="test_skill",
            version="0.1.0",
            steps=[SkillStep(tool_name="echo", output_key="result")],
        )
        assert manifest.name == "test_skill"
        assert len(manifest.steps) == 1


class TestSkillExecutor:
    def _make_executor(self):
        tools = [EchoTool(), UpperTool()]
        tool_executor = ToolExecutor(tools)
        return SkillExecutor(tool_executor)

    def test_single_step(self):
        executor = self._make_executor()
        manifest = SkillManifest(
            name="single",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "hello"}',
                    output_key="result",
                )
            ],
        )
        result = executor.run(manifest)
        assert result.success
        assert result.context.get("result") == "hello"

    def test_multi_step_pipeline(self):
        executor = self._make_executor()
        manifest = SkillManifest(
            name="pipeline",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "hello world"}',
                    output_key="echoed",
                ),
                SkillStep(
                    tool_name="upper",
                    arguments_template='{"text": "{echoed}"}',
                    output_key="uppered",
                ),
            ],
        )
        result = executor.run(manifest)
        assert result.success
        assert result.context.get("uppered") == "HELLO WORLD"

    def test_step_failure_stops_pipeline(self):
        executor = self._make_executor()
        manifest = SkillManifest(
            name="failing",
            steps=[
                SkillStep(tool_name="nonexistent", output_key="x"),
                SkillStep(tool_name="echo", output_key="y"),
            ],
        )
        result = executor.run(manifest)
        assert not result.success
        assert len(result.step_results) == 1

    def test_initial_context(self):
        executor = self._make_executor()
        manifest = SkillManifest(
            name="with_ctx",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{greeting}"}',
                    output_key="result",
                )
            ],
        )
        result = executor.run(manifest, initial_context={"greeting": "hi"})
        assert result.success
        assert result.context.get("result") == "hi"

    def test_events_emitted(self):
        bus = EventBus(record_history=True)
        tools = [EchoTool()]
        tool_executor = ToolExecutor(tools)
        executor = SkillExecutor(tool_executor, bus=bus)

        manifest = SkillManifest(
            name="evented",
            steps=[SkillStep(tool_name="echo", arguments_template='{"text": "x"}')],
        )
        executor.run(manifest)
        event_types = {e.event_type for e in bus.history}
        assert EventType.SKILL_EXECUTE_START in event_types
        assert EventType.SKILL_EXECUTE_END in event_types


HOSTILE = 'line one\nsaid "hi" in C:\\new\t{other} \x1b[0m'


class TestTemplateRendering:
    """Regression: values were pasted raw into the JSON template."""

    @staticmethod
    def _render(template, **ctx):
        return json.loads(SkillExecutor._render_template(template, ctx))

    def test_text_cannot_break_out_of_its_string(self):
        assert self._render('{"text": "<{value}>"}', value=HOSTILE) == {
            "text": f"<{HOSTILE}>"
        }

    def test_a_value_cannot_add_an_argument(self):
        value = 'x", "path": "/etc/passwd'
        assert self._render('{"text": "{value}"}', value=value) == {"text": value}

    def test_a_value_is_not_rendered_again(self):
        rendered = self._render('{"text": "{a} {b}"}', a="{b}", b="secret")
        assert rendered == {"text": "{b} secret"}

    def test_nested_objects_lists_and_keys(self):
        template = '{"{key}": [{"deep": ["{value}", 1]}, "{value}"], "n": null}'
        assert self._render(template, key='a"b', value=HOSTILE) == {
            'a"b': [{"deep": [HOSTILE, 1]}, HOSTILE],
            "n": None,
        }

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (5, 5),
            (True, True),
            (["a", "b\n"], ["a", "b\n"]),
            ("5", 5),
            ('{"a": [1]}', {"a": [1]}),
            ("plain text", "plain text"),
            (HOSTILE, HOSTILE),
        ],
    )
    def test_placeholder_outside_quotes_is_one_json_value(self, value, expected):
        rendered = self._render('{"count": {value}, "list": [{value}]}', value=value)
        assert rendered == {"count": expected, "list": [expected]}

    def test_a_value_that_is_not_text_is_json_inside_a_string(self):
        assert self._render('{"text": "n={value}"}', value=[1, "a"]) == {
            "text": 'n=[1, "a"]'
        }

    def test_escapes_and_unknown_placeholders_of_the_template_stay(self):
        template = r'{"text": "a \"{missing}\" \\ {value}"}'
        assert self._render(template, value="v") == {"text": 'a "{missing}" \\ v'}

    def test_unknown_placeholder_outside_quotes_fails_the_step(self):
        executor = SkillExecutor(ToolExecutor([EchoTool()]))
        step = SkillStep(tool_name="echo", arguments_template='{"text": {missing}}')
        result = executor.run(SkillManifest(name="s", steps=[step]))
        assert not result.success
        assert "no value for {missing}" in result.step_results[0].content

    def test_pipeline_passes_multi_line_output_on(self):
        executor = SkillExecutor(ToolExecutor([EchoTool(), UpperTool()]))
        steps = [
            SkillStep(
                tool_name="echo",
                arguments_template='{"text": "{value}"}',
                output_key="first",
            ),
            SkillStep(
                tool_name="upper",
                arguments_template='{"text": "{first}"}',
                output_key="second",
            ),
        ]
        manifest = SkillManifest(name="s", steps=steps)
        result = executor.run(manifest, initial_context={"value": HOSTILE})
        assert result.success
        assert result.context["second"] == HOSTILE.upper()


class TestSkillCapabilities:
    def _manifest(self):
        return SkillManifest(
            name="capskill",
            required_capabilities=["network:fetch"],
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "hello"}',
                    output_key="result",
                )
            ],
        )

    def test_without_a_policy_capability_skills_run(self):
        executor = SkillExecutor(ToolExecutor([EchoTool()]))
        result = executor.run(self._manifest())
        assert result.success
        assert result.context.get("result") == "hello"

    def test_the_policy_checks_the_skills_declared_capabilities(self):
        from alp.core.types import ToolCall
        from alp.skills.tool_adapter import SkillTool

        class _DenyNetwork:
            def check(self, agent_id: str, capability: str, tool_name: str) -> bool:
                return capability != "network:fetch"

        echo = EchoTool()
        skill = SkillTool(self._manifest(), SkillExecutor(ToolExecutor([echo])))
        outer = ToolExecutor([skill], capability_policy=_DenyNetwork())
        result = outer.execute(ToolCall(id="c1", name="skill_capskill", arguments="{}"))
        assert not result.success
        assert "network:fetch" in result.content


class TestSkillStepExtended:
    def test_step_with_skill_name(self):
        step = SkillStep(skill_name="summarize", output_key="result")
        assert step.skill_name == "summarize"
        assert step.tool_name == ""

    def test_step_either_tool_or_skill(self):
        step_tool = SkillStep(tool_name="web_search")
        step_skill = SkillStep(skill_name="summarize")
        assert step_tool.tool_name == "web_search"
        assert step_tool.skill_name == ""
        assert step_skill.skill_name == "summarize"
        assert step_skill.tool_name == ""


class TestSkillManifestExtended:
    def test_manifest_with_tags_and_depends(self):
        manifest = SkillManifest(
            name="test",
            tags=["research"],
            depends=["summarize"],
        )
        assert manifest.tags == ["research"]
        assert manifest.depends == ["summarize"]

    def test_manifest_with_invocation_flags(self):
        manifest = SkillManifest(
            name="test",
            user_invocable=False,
            disable_model_invocation=True,
        )
        assert not manifest.user_invocable
        assert manifest.disable_model_invocation

    def test_manifest_with_markdown_content(self):
        manifest = SkillManifest(
            name="test",
            markdown_content="When asked to research...",
        )
        assert manifest.markdown_content == "When asked to research..."


class TestSkillExecutorSubSkills:
    def test_sub_skill_delegation(self):
        """Executor delegates skill_name steps to a skill resolver."""
        tools = [EchoTool(), UpperTool()]
        tool_executor = ToolExecutor(tools)
        executor = SkillExecutor(tool_executor)

        child_manifest = SkillManifest(
            name="upper_skill",
            steps=[
                SkillStep(
                    tool_name="upper",
                    arguments_template='{"text": "{text}"}',
                    output_key="uppered",
                ),
            ],
        )

        def resolve_skill(name, context):
            from alp.skills.executor import SkillResult

            if name == "upper_skill":
                return executor.run(child_manifest, initial_context=context)
            return SkillResult(skill_name=name, success=False)

        executor.set_skill_resolver(resolve_skill)

        parent_manifest = SkillManifest(
            name="parent",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "hello"}',
                    output_key="echoed",
                ),
                SkillStep(
                    skill_name="upper_skill",
                    arguments_template='{"text": "{echoed}"}',
                    output_key="result",
                ),
            ],
        )
        result = executor.run(parent_manifest)
        assert result.success
        assert result.context.get("result") == "HELLO"

    def test_sub_skill_failure_stops_pipeline(self):
        tools = [EchoTool()]
        tool_executor = ToolExecutor(tools)
        executor = SkillExecutor(tool_executor)

        def resolve_skill(name, context):
            from alp.skills.executor import SkillResult

            return SkillResult(skill_name=name, success=False)

        executor.set_skill_resolver(resolve_skill)

        manifest = SkillManifest(
            name="parent",
            steps=[
                SkillStep(skill_name="nonexistent", output_key="x"),
                SkillStep(tool_name="echo", output_key="y"),
            ],
        )
        result = executor.run(manifest)
        assert not result.success
        assert len(result.step_results) == 1

    @staticmethod
    def _run_nested(child_steps, *, template='{"question": "{value}"}', value="q"):
        """Run a parent whose second step is a skill made of *child_steps*."""
        executor = SkillExecutor(ToolExecutor([EchoTool(), UpperTool()]))
        child = SkillManifest(name="child", steps=child_steps)
        executor.set_skill_resolver(
            lambda _name, context: executor.run(child, initial_context=context)
        )
        steps = [
            SkillStep(
                tool_name="echo",
                arguments_template='{"text": "earlier"}',
                output_key="earlier",
            ),
            SkillStep(
                skill_name="child", arguments_template=template, output_key="answer"
            ),
        ]
        parent = SkillManifest(name="parent", steps=steps)
        return executor.run(parent, initial_context={"value": value})

    def test_sub_skill_without_output_key_returns_its_last_result(self):
        """Regression: the parent got the child's own argument back."""
        step = SkillStep(tool_name="upper", arguments_template='{"text": "{question}"}')
        result = self._run_nested([step], value=HOSTILE)
        assert result.success
        assert result.context["answer"] == HOSTILE.upper()

    def test_failing_sub_skill_returns_its_error(self):
        """Regression: the parent got the value of an earlier step."""
        steps = [
            SkillStep(
                tool_name="echo",
                arguments_template='{"text": "fine"}',
                output_key="child_first",
            ),
            SkillStep(tool_name="gone", arguments_template="{}"),
        ]
        result = self._run_nested(steps)
        assert not result.success
        assert result.step_results[-1].content == "Unknown tool: gone"

    @pytest.mark.parametrize(
        ("template", "message"),
        [
            ('{"question": }', "Invalid arguments JSON"),
            ('["{value}"]', "expected a JSON object, got list"),
        ],
    )
    def test_sub_skill_with_unusable_arguments_fails(self, template, message):
        """Regression: the child ran with no arguments at all."""
        step = SkillStep(tool_name="echo", arguments_template='{"text": "ran"}')
        result = self._run_nested([step], template=template)
        assert not result.success
        assert message in result.step_results[-1].content

    def test_sub_skill_without_steps_fails(self):
        result = self._run_nested([])
        assert not result.success
        assert result.step_results[-1].content == "Skill 'child' has no steps to run"


class TestSkillTool:
    def test_skill_as_tool(self):
        from alp.skills.tool_adapter import SkillTool

        tools = [EchoTool()]
        tool_executor = ToolExecutor(tools)
        executor = SkillExecutor(tool_executor)
        manifest = SkillManifest(
            name="tool_skill",
            description="A skill exposed as a tool",
            steps=[
                SkillStep(
                    tool_name="echo",
                    arguments_template='{"text": "{input}"}',
                    output_key="result",
                )
            ],
        )
        skill_tool = SkillTool(manifest, executor)
        assert skill_tool.spec.name == "skill_tool_skill"
        result = skill_tool.execute(input="hello")
        assert result.success
