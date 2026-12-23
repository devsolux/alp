"""SkillExecutor — runs skill steps sequentially through ToolExecutor."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from alp.core.events import EventBus, EventType
from alp.core.types import ToolCall, ToolResult
from alp.skills.types import SkillManifest
from alp.tools._stubs import ToolExecutor


@dataclass(slots=True)
class SkillResult:
    skill_name: str = ""
    success: bool = True
    step_results: list[ToolResult] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)


# Resolver callback: given a skill name and the current context, returns a SkillResult.
SkillResolver = Callable[[str, dict[str, Any]], SkillResult]

PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
# A JSON string of a template, or a placeholder outside one.
_TEMPLATE_TOKEN_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\{(\w+)\}')


class SkillExecutor:
    """Execute a skill manifest step-by-step.

    Each step's arguments_template supports ``{key}`` placeholders
    that are resolved from the context dict (populated by prior step outputs).
    """

    def __init__(
        self,
        tool_executor: ToolExecutor,
        *,
        bus: EventBus | None = None,
    ) -> None:
        self._tool_executor = tool_executor
        self._bus = bus
        self._skill_resolver: SkillResolver | None = None

    def set_skill_resolver(self, resolver: SkillResolver) -> None:
        """Register a callback used to delegate ``skill_name`` steps."""
        self._skill_resolver = resolver

    def tool_limits(self) -> dict[str, float]:
        """The time limit in seconds of each tool a step can call."""
        return {
            spec.name: spec.timeout_seconds
            for spec in self._tool_executor.available_tools()
        }

    def run(
        self,
        manifest: SkillManifest,
        *,
        initial_context: dict[str, Any] | None = None,
    ) -> SkillResult:
        """Execute all steps in a skill manifest."""
        ctx: dict[str, Any] = dict(initial_context or {})
        all_results: list[ToolResult] = []

        if self._bus:
            self._bus.publish(
                EventType.SKILL_EXECUTE_START,
                {"skill": manifest.name, "steps": len(manifest.steps)},
            )

        for i, step in enumerate(manifest.steps):
            step_id = step.tool_name or step.skill_name

            # Render template
            try:
                rendered = self._render_template(step.arguments_template, ctx)
            except Exception as exc:
                result = ToolResult(
                    tool_name=step_id,
                    content=f"Template rendering error: {exc}",
                    success=False,
                )
                all_results.append(result)
                break

            if step.skill_name:
                # Delegate to sub-skill resolver
                result = self._run_sub_skill(step.skill_name, rendered, ctx)
            else:
                # Execute via tool executor
                tool_call = ToolCall(
                    id=f"skill_{manifest.name}_{i}",
                    name=step.tool_name,
                    arguments=rendered,
                )
                result = self._tool_executor.execute(tool_call)

            all_results.append(result)

            if not result.success:
                break

            # Store output in context
            if step.output_key:
                ctx[step.output_key] = result.content

        success = all(r.success for r in all_results)

        if self._bus:
            self._bus.publish(
                EventType.SKILL_EXECUTE_END,
                {"skill": manifest.name, "success": success},
            )

        return SkillResult(
            skill_name=manifest.name,
            success=success,
            step_results=all_results,
            context=ctx,
        )

    def _run_sub_skill(
        self,
        skill_name: str,
        rendered_args: str,
        parent_ctx: dict[str, Any],
    ) -> ToolResult:
        """Run a nested skill and return its last step's result as this step's."""

        def fail(content: str) -> ToolResult:
            return ToolResult(tool_name=skill_name, content=content, success=False)

        if self._skill_resolver is None:
            return fail(f"No skill resolver registered for sub-skill '{skill_name}'")

        try:
            args = json.loads(rendered_args or "{}")
        except json.JSONDecodeError as exc:
            return fail(f"Invalid arguments JSON: {exc}")
        if not isinstance(args, dict):
            return fail(
                f"Invalid arguments: expected a JSON object, got {type(args).__name__}."
            )

        sub_result = self._skill_resolver(skill_name, {**parent_ctx, **args})
        if not sub_result.step_results:
            return fail(f"Skill '{skill_name}' has no steps to run")
        # The last step that ran: the skill's output, or the step that failed.
        return ToolResult(
            tool_name=skill_name,
            content=sub_result.step_results[-1].content,
            success=sub_result.success,
        )

    @staticmethod
    def _render_template(template: str, ctx: dict[str, Any]) -> str:
        """Fill the ``{key}`` placeholders of a JSON *template* from *ctx*.

        Each JSON string is decoded, filled and encoded again, so no value can
        end the string it stands in. A placeholder outside quotes becomes one
        JSON value. An unknown placeholder stays as it is inside a string.
        """

        def fill(match: re.Match) -> str:
            value = ctx.get(match[1], match[0])
            return value if isinstance(value, str) else json.dumps(value)

        def render(match: re.Match) -> str:
            key = match[1]
            if key is None:
                return json.dumps(PLACEHOLDER_RE.sub(fill, json.loads(match[0])))
            if key not in ctx:
                raise ValueError(f"no value for {match[0]}")
            return json.dumps(_as_json(ctx[key]))

        return _TEMPLATE_TOKEN_RE.sub(render, template)


def _as_json(value: Any) -> Any:
    """What *value* means outside quotes: text that is JSON is that JSON."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


__all__ = ["PLACEHOLDER_RE", "SkillExecutor", "SkillResolver", "SkillResult"]
