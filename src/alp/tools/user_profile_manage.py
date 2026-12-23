"""Manage persistent user profile (USER.md)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from alp.core.paths import get_config_dir
from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._entry_file import EntryFile
from alp.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("user_profile_manage")
class UserProfileManageTool(BaseTool):
    """Manage persistent user profile (USER.md)."""

    def __init__(self, user_path: Path | str | None = None) -> None:
        if user_path is None:
            user_path = get_config_dir() / "USER.md"
        self._file = EntryFile(Path(user_path).expanduser(), "User profile")

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="user_profile_manage",
            description=("Read, add, update, or remove entries in user profile."),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["read", "add", "update", "remove"],
                        "description": "Action to perform on user profile.",
                    },
                    "entry": {
                        "type": "string",
                        "description": (
                            "The profile entry. To update or remove one, pass its"
                            " whole text as 'read' shows it."
                        ),
                    },
                    "new_entry": {
                        "type": "string",
                        "description": (
                            "Replacement content (for update action only)."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="memory",
        )

    def execute(self, **params: Any) -> ToolResult:
        success, content = self._file.run(
            params.get("action", "read"), params.get("entry"), params.get("new_entry")
        )
        return ToolResult(tool_name=self.spec.name, success=success, content=content)
