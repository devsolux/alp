"""Image generation tool — generate images via OpenAI GPT Image."""

from __future__ import annotations

import base64
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._paths import resolve_allowed_dirs, write_path_error
from alp.tools._stubs import BaseTool, ToolSpec

_MODEL = "gpt-image-2.6-flare"
_VALID_SIZES = {"1024x1024", "1536x1024", "1024x1536"}

# Seconds to wait for the image; a detailed prompt can take minutes.
_TIMEOUT = 300.0


@ToolRegistry.register("image_generate")
class ImageGenerateTool(BaseTool):
    """Generate images from text descriptions via OpenAI GPT Image."""

    tool_id = "image_generate"
    is_local = False

    def __init__(self, allowed_dirs: list[str] | None = None) -> None:
        # The image file follows the same write policy as ``file_write``.
        self._allowed_dirs_param = allowed_dirs

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="image_generate",
            description=(
                "Generate an image from a text description. Saves it as a PNG"
                " file and returns the file path."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "Text description of the image to generate.",
                    },
                    "size": {
                        "type": "string",
                        "description": (
                            "Image size: '1024x1024', '1536x1024' (landscape)"
                            " or '1024x1536' (portrait). Default '1024x1024'."
                        ),
                    },
                    "output_path": {
                        "type": "string",
                        "description": (
                            "File path to save the image to. Default: a new file."
                        ),
                    },
                    "provider": {
                        "type": "string",
                        "description": "Image generation provider. Default 'openai'.",
                    },
                },
                "required": ["prompt"],
            },
            category="media",
            # Longer than the request may take, so that its own timeout comes
            # first.
            timeout_seconds=_TIMEOUT + 10.0,
            required_capabilities=["network:fetch"],
        )

    def execute(self, **params: Any) -> ToolResult:
        prompt = params.get("prompt", "")
        if not prompt:
            return ToolResult(
                tool_name="image_generate",
                content="No prompt provided.",
                success=False,
            )

        size = params.get("size", "1024x1024")
        if size not in _VALID_SIZES:
            return ToolResult(
                tool_name="image_generate",
                content=(
                    f"Invalid size '{size}'."
                    f" Must be one of: {', '.join(sorted(_VALID_SIZES))}."
                ),
                success=False,
            )

        provider = params.get("provider", "openai")
        if provider != "openai":
            return ToolResult(
                tool_name="image_generate",
                content=(
                    f"Unsupported provider '{provider}'. Only 'openai' is supported."
                ),
                success=False,
            )

        try:
            import openai
        except ImportError:
            return ToolResult(
                tool_name="image_generate",
                content=(
                    "openai package not installed. Install with: pip install openai"
                ),
                success=False,
            )

        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            return ToolResult(
                tool_name="image_generate",
                content="No API key configured. Set OPENAI_API_KEY.",
                success=False,
            )

        # Check the destination before paying for an image.
        try:
            save_path, denied = self._save_path(str(params.get("output_path") or ""))
        except ValueError as exc:
            denied = f"Access denied: {exc}"
        if denied:
            return ToolResult(tool_name="image_generate", content=denied, success=False)

        try:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            # No retries: each one could pay for another image.
            client = openai.OpenAI(timeout=_TIMEOUT, max_retries=0)
            response = client.images.generate(
                model=_MODEL,
                prompt=prompt,
                size=size,
                n=1,
            )
            # GPT Image models return the image itself, never a URL.
            image = base64.b64decode(response.data[0].b64_json)
        except Exception as exc:
            return ToolResult(
                tool_name="image_generate",
                content=f"Image generation error: {exc}",
                success=False,
            )

        try:
            save_path.write_bytes(image)
        except OSError as exc:
            return ToolResult(
                tool_name="image_generate",
                content=f"Image generated but failed to save: {exc}",
                success=False,
            )

        return ToolResult(
            tool_name="image_generate",
            content=f"Image saved to {save_path}",
            success=True,
            metadata={
                "path": str(save_path),
                "size": size,
                "provider": provider,
                "model": _MODEL,
            },
        )

    def _save_path(self, output_path: str) -> tuple[Path, str | None]:
        """Resolve *output_path* and say why it may not be written, if so.

        Without one, the image gets a new name in the first allowed directory,
        or in a temporary directory when every path is allowed.
        """
        allowed_dirs = [
            Path(d).expanduser().resolve()
            for d in resolve_allowed_dirs(self._allowed_dirs_param)
        ]
        if not output_path:
            output_path = f"image-{uuid.uuid4().hex[:8]}.png"
            if not allowed_dirs:
                return Path(tempfile.mkdtemp(prefix="alp-image-")) / output_path, None
        path = Path(output_path).expanduser()
        if not path.is_absolute() and allowed_dirs:
            # A relative name means "inside the sandbox", not the process cwd.
            path = allowed_dirs[0] / path
        denied = write_path_error(path, output_path, allowed_dirs)
        if denied is None and path.is_dir():
            denied = f"{output_path} is a directory."
        return path, denied


__all__ = ["ImageGenerateTool"]
