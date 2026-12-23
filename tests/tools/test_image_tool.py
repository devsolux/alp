"""Tests for the image_generate tool."""

from __future__ import annotations

import base64
import builtins
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

from alp.tools.image_tool import ImageGenerateTool

PNG = b"\x89PNG\r\n\x1a\nfake-image-data"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _mock_openai(monkeypatch):
    """Replace the SDK module. respx cannot: the SDK does not use httpx."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    image = MagicMock()
    image.b64_json = _b64(PNG)
    client = MagicMock()
    client.images.generate.return_value.data = [image]
    openai = MagicMock()
    openai.OpenAI.return_value = client
    monkeypatch.setitem(sys.modules, "openai", openai)
    return client


class TestImageGenerateTool:
    def test_spec(self):
        tool = ImageGenerateTool()
        assert tool.spec.name == "image_generate"
        assert tool.spec.category == "media"
        assert "prompt" in tool.spec.parameters["properties"]
        assert "prompt" in tool.spec.parameters["required"]
        assert tool.spec.required_capabilities == ["network:fetch"]

    def test_tool_id(self):
        tool = ImageGenerateTool()
        assert tool.tool_id == "image_generate"

    def test_no_prompt(self):
        tool = ImageGenerateTool()
        result = tool.execute(prompt="")
        assert result.success is False
        assert "No prompt" in result.content

    def test_no_prompt_param(self):
        tool = ImageGenerateTool()
        result = tool.execute()
        assert result.success is False
        assert "No prompt" in result.content

    def test_invalid_size(self):
        tool = ImageGenerateTool()
        result = tool.execute(prompt="a cat", size="999x999")
        assert result.success is False
        assert "Invalid size" in result.content
        # A DALL-E size that GPT Image refuses.
        assert "Invalid size" in tool.execute(prompt="a cat", size="512x512").content

    def test_unsupported_provider(self):
        tool = ImageGenerateTool()
        result = tool.execute(prompt="a cat", provider="midjourney")
        assert result.success is False
        assert "Unsupported provider" in result.content

    def test_openai_not_installed(self, monkeypatch):
        """Simulate openai package not being installed."""
        monkeypatch.delitem(sys.modules, "openai", raising=False)
        original_import = builtins.__import__

        def _mock_import(name, *args, **kwargs):
            if name == "openai":
                raise ImportError("No module named 'openai'")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _mock_import)

        tool = ImageGenerateTool()
        result = tool.execute(prompt="a cat")
        assert result.success is False
        assert "openai package not installed" in result.content

    def test_no_api_key(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        mock_openai = MagicMock()
        monkeypatch.setitem(sys.modules, "openai", mock_openai)

        make_dir = MagicMock()
        monkeypatch.setattr(tempfile, "mkdtemp", make_dir)

        tool = ImageGenerateTool(allowed_dirs=[])
        result = tool.execute(prompt="a cat")
        assert result.success is False
        assert "No API key" in result.content
        make_dir.assert_not_called()

    def test_asks_a_current_model_and_saves_the_image(self, monkeypatch, tmp_path):
        """dall-e-3 is retired; GPT Image answers in base64 (regression)."""
        client = _mock_openai(monkeypatch)
        output_file = tmp_path / "new" / "output.png"
        result = ImageGenerateTool(allowed_dirs=[]).execute(
            prompt="a cat", size="1536x1024", output_path=str(output_file)
        )
        assert result.success is True, result.content
        assert output_file.read_bytes() == PNG
        assert result.content == f"Image saved to {output_file}"
        assert result.metadata["path"] == str(output_file)
        client.images.generate.assert_called_once_with(
            model="gpt-image-2.6-flare", prompt="a cat", size="1536x1024", n=1
        )

    def test_without_output_path_the_image_goes_to_a_new_file(
        self, monkeypatch, tmp_path
    ):
        _mock_openai(monkeypatch)
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
        (tmp_path / "tmp").mkdir()
        box = tmp_path / "box"
        for allowed, parent in (([], tmp_path / "tmp"), ([str(box)], box.resolve())):
            tool = ImageGenerateTool(allowed_dirs=allowed)
            paths = [
                Path(tool.execute(prompt="a cat").metadata["path"]) for _ in range(2)
            ]
            assert paths[0] != paths[1]
            for path in paths:
                assert path.is_relative_to(parent)
                assert path.read_bytes() == PNG

    def test_failed_save_is_an_error(self, monkeypatch, tmp_path):
        client = _mock_openai(monkeypatch)
        tool = ImageGenerateTool(allowed_dirs=[])
        # Known before the image is paid for.
        (tmp_path / "file").write_text("", encoding="utf-8")
        for path in (tmp_path, tmp_path / "file" / "cat.png"):
            result = tool.execute(prompt="a cat", output_path=str(path))
            assert result.success is False
        client.images.generate.assert_not_called()

        monkeypatch.setattr(Path, "write_bytes", MagicMock(side_effect=OSError("full")))
        result = tool.execute(prompt="a cat", output_path=str(tmp_path / "cat.png"))
        assert result.success is False
        assert "failed to save: full" in result.content

    def test_executor_waits_longer_than_the_request(self, monkeypatch, tmp_path):
        _mock_openai(monkeypatch)
        tool = ImageGenerateTool(allowed_dirs=[str(tmp_path)])
        tool.execute(prompt="a cat")
        options = sys.modules["openai"].OpenAI.call_args.kwargs
        assert options["max_retries"] == 0
        assert 120 <= options["timeout"] < tool.spec.timeout_seconds

    def test_api_error(self, monkeypatch, tmp_path):
        monkeypatch.setenv("OPENAI_API_KEY", "test-key")
        mock_client = MagicMock()
        mock_client.images.generate.side_effect = RuntimeError("Rate limit exceeded")

        mock_openai = MagicMock()
        mock_openai.OpenAI.return_value = mock_client
        monkeypatch.setitem(sys.modules, "openai", mock_openai)

        tool = ImageGenerateTool(allowed_dirs=[str(tmp_path)])
        result = tool.execute(prompt="a cat")
        assert result.success is False
        assert "Image generation error" in result.content

    def test_to_openai_function(self):
        tool = ImageGenerateTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "image_generate"


class TestImageOutputPathPolicy:
    """``output_path`` follows the ``file_write`` policy (security regression)."""

    def test_sensitive_output_path_is_refused_before_generating(
        self, monkeypatch, tmp_path
    ):
        client = _mock_openai(monkeypatch)
        tool = ImageGenerateTool(allowed_dirs=[])
        for name in (".env", "id_rsa", "server.pem"):
            result = tool.execute(prompt="a cat", output_path=str(tmp_path / name))
            assert result.success is False
            assert "sensitive file" in result.content
            assert not (tmp_path / name).exists()
        client.images.generate.assert_not_called()

    def test_output_path_inside_git_directory_is_refused(self, monkeypatch, tmp_path):
        client = _mock_openai(monkeypatch)
        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        tool = ImageGenerateTool(allowed_dirs=[str(tmp_path)])
        for relative in (".git/hooks/pre-commit", ".GIT/config"):
            result = tool.execute(prompt="a cat", output_path=relative)
            assert result.success is False
            assert ".git" in result.content
        assert not (tmp_path / ".git" / "hooks" / "pre-commit").exists()
        client.images.generate.assert_not_called()

    def test_output_path_outside_allowed_dirs_is_refused(self, monkeypatch, tmp_path):
        client = _mock_openai(monkeypatch)
        box = tmp_path / "box"
        box.mkdir()
        outside = tmp_path / "outside.png"
        tool = ImageGenerateTool(allowed_dirs=[str(box)])
        for path in (str(outside), "../outside.png"):
            result = tool.execute(prompt="a cat", output_path=path)
            assert result.success is False
            assert "outside allowed directories" in result.content
        assert not outside.exists()
        client.images.generate.assert_not_called()

    def test_relative_output_path_lands_in_the_allowed_dir(self, monkeypatch, tmp_path):
        _mock_openai(monkeypatch)
        tool = ImageGenerateTool(allowed_dirs=[str(tmp_path)])
        result = tool.execute(prompt="a cat", output_path="cat.png")
        assert result.success is True, result.content
        assert (tmp_path / "cat.png").read_bytes() == PNG

    def test_registry_passes_the_configured_allow_list(self, tmp_path):
        from alp.core.config import ALPConfig
        from alp.tools._paths import file_tool_kwargs

        config = ALPConfig()
        config.security.allowed_dirs = [str(tmp_path)]
        assert file_tool_kwargs("image_generate", config) == {
            "allowed_dirs": [str(tmp_path)]
        }
