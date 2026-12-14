"""The native tool catalog: every built-in tool, instantiated.

:class:`~alp.system.builder.SystemBuilder` takes its tools from here, and the
inbound MCP server (:mod:`alp.mcp.server`) picks the tools it exposes from
the same list. Membership grants nothing: each consumer applies its own
selection and every call still goes through
:class:`~alp.tools._stubs.ToolExecutor`.

Tool classes are imported directly, so the catalog does not depend on
registration order; tools a plugin registered in ``ToolRegistry`` are added
after them. Operator control tools are never part of it.
"""

from __future__ import annotations

import importlib
import logging

from alp.tools._stubs import BaseTool, is_control_tool

logger = logging.getLogger(__name__)

# (module, class) of each built-in tool, in catalog order.
_BUILTIN_CLASSES: tuple[tuple[str, str], ...] = (
    ("alp.tools.calculator", "CalculatorTool"),
    ("alp.tools.think", "ThinkTool"),
    ("alp.tools.file_read", "FileReadTool"),
    ("alp.tools.web_search", "WebSearchTool"),
    ("alp.tools.code_interpreter", "CodeInterpreterTool"),
    ("alp.tools.repl", "ReplTool"),
    ("alp.tools.storage_tools", "MemoryStoreTool"),
    ("alp.tools.storage_tools", "MemoryRetrieveTool"),
    ("alp.tools.storage_tools", "MemorySearchTool"),
    ("alp.tools.storage_tools", "MemoryIndexTool"),
    ("alp.tools.channel_tools", "ChannelSendTool"),
    ("alp.tools.channel_tools", "ChannelListTool"),
    ("alp.tools.channel_tools", "ChannelStatusTool"),
    # The LLM and retrieval tools get their engine/backend injected later.
    ("alp.tools.llm_tool", "LLMTool"),
    ("alp.tools.retrieval", "RetrievalTool"),
)

# Tools that take the configured filesystem policy.
_FILESYSTEM_TOOLS = frozenset(
    {"file_read", "file_write", "apply_patch", "browser_screenshot"}
)


def builtin_tools(*, allowed_dirs: list[str] | None = None) -> list[BaseTool]:
    """Instantiate the built-in tools and the plugin-registered ones.

    *allowed_dirs* is the configuration's filesystem policy, passed to the
    filesystem tools. A tool that fails to import or construct is skipped
    with a warning.
    """
    tools: list[BaseTool] = []
    for module_name, class_name in _BUILTIN_CLASSES:
        try:
            cls = getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError):
            continue
        try:
            if getattr(cls, "tool_id", None) in _FILESYSTEM_TOOLS:
                tools.append(cls(allowed_dirs=allowed_dirs))
            else:
                tools.append(cls())
        except Exception as exc:
            logger.warning("Failed to instantiate tool from %r: %s", cls, exc)

    try:
        from alp.core.registry import ToolRegistry

        known = {tool.spec.name for tool in tools}
        for key in ToolRegistry.keys():
            if key in known:
                continue
            try:
                kwargs = (
                    {"allowed_dirs": allowed_dirs} if key in _FILESYSTEM_TOOLS else {}
                )
                tool = ToolRegistry.create(key, **kwargs)
            except Exception as exc:
                logger.warning("Failed to register user tool: %s", exc)
                continue
            if isinstance(tool, BaseTool) and not is_control_tool(tool):
                tools.append(tool)
    except Exception as exc:
        logger.warning("Failed to discover tools from registry: %s", exc)
    return tools


__all__ = ["builtin_tools"]
