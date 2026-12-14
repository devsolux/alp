"""The native tool catalog (``alp.tools.catalog``)."""

from __future__ import annotations

from unittest.mock import call, patch

from alp.core.registry import ToolRegistry
from alp.tools.catalog import builtin_tools
from alp.tools.think import ThinkTool


def test_catalog_has_the_core_tools():
    names = {tool.spec.name for tool in builtin_tools()}
    for expected in (
        "calculator",
        "think",
        "file_read",
        "memory_store",
        "memory_retrieve",
        "memory_search",
        "memory_index",
    ):
        assert expected in names


def test_registry_tools_get_the_filesystem_policy():
    with (
        patch.object(
            ToolRegistry, "keys", return_value=["apply_patch", "browser_screenshot"]
        ),
        patch.object(ToolRegistry, "create") as create_tool,
    ):
        builtin_tools(allowed_dirs=["/sandbox"])

    assert create_tool.call_args_list == [
        call("apply_patch", allowed_dirs=["/sandbox"]),
        call("browser_screenshot", allowed_dirs=["/sandbox"]),
    ]


def test_file_read_gets_the_filesystem_policy(tmp_path):
    tools = builtin_tools(allowed_dirs=[str(tmp_path)])
    (file_read,) = [t for t in tools if t.spec.name == "file_read"]
    assert file_read._allowed_dirs == [tmp_path.resolve()]


def test_control_tools_are_never_in_the_catalog():
    from alp.tools.skill_manage import SkillManageTool

    class _Extra(ThinkTool):
        @property
        def spec(self):
            spec = super().spec
            spec.name = "registered_extra"
            return spec

    extra = _Extra()
    with (
        patch.object(
            ToolRegistry, "keys", return_value=["skill_manage", "registered_extra"]
        ),
        patch.object(
            ToolRegistry,
            "create",
            side_effect=lambda key, **_: (
                SkillManageTool() if key == "skill_manage" else extra
            ),
        ),
    ):
        names = {tool.spec.name for tool in builtin_tools()}

    assert "registered_extra" in names
    assert "skill_manage" not in names


def test_a_failing_registry_tool_is_skipped():
    with (
        patch.object(ToolRegistry, "keys", return_value=["broken"]),
        patch.object(ToolRegistry, "create", side_effect=RuntimeError("boom")),
    ):
        names = {tool.spec.name for tool in builtin_tools()}
    assert "broken" not in names
    assert "calculator" in names
