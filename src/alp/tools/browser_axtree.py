"""Browser accessibility tree extraction tool.

Extracts the accessibility tree (AX tree) from the current browser page as
Playwright's ARIA snapshot: an indented YAML list with the role, name, state
and text of each element. Used by top-performing agents on WebArena-family
benchmarks.
"""

from __future__ import annotations

from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.browser import _leave_if_private, _session, on_browser_thread


@ToolRegistry.register("browser_axtree")
class BrowserAXTreeTool(BaseTool):
    """Extract the accessibility tree from the current browser page."""

    tool_id = "browser_axtree"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_axtree",
            description=(
                "Extract the accessibility tree from the current browser page. "
                "Returns a structured text representation with element roles, "
                "names, values, and states. More structured than raw HTML."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "max_depth": {
                        "type": "integer",
                        "description": "Maximum tree depth to traverse. Default: 10.",
                    },
                },
            },
            category="browser",
            required_capabilities=["network:fetch"],
        )

    @on_browser_thread
    def execute(self, **params: Any) -> ToolResult:
        try:
            max_depth = int(params.get("max_depth") or 10)
        except (TypeError, ValueError):
            max_depth = 0
        if max_depth < 1:
            return self._error("max_depth must be a positive integer.")

        try:
            page = _session.page
            landed_error = _leave_if_private(page)
            if landed_error:
                return self._error(f"SSRF blocked: {landed_error}")
            tree = page.locator("body").aria_snapshot(depth=max_depth)
        except ImportError as exc:
            return self._error(f"Playwright not installed: {exc}")
        except Exception as exc:
            return self._error(f"AX tree extraction error: {exc}")
        if not tree.strip():
            return self._error("No accessibility tree available.")
        return ToolResult(tool_name="browser_axtree", content=tree, success=True)

    @staticmethod
    def _error(message: str) -> ToolResult:
        return ToolResult(tool_name="browser_axtree", content=message, success=False)


__all__ = ["BrowserAXTreeTool"]
