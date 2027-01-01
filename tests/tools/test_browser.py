"""Tests for browser automation tools."""

from __future__ import annotations

import base64
import contextlib
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch

import psutil
import pytest

from alp.core.registry import ToolRegistry

# ---------------------------------------------------------------------------
# Helpers — mock the _session before importing tools
# ---------------------------------------------------------------------------


def _make_mock_page():
    """Create a fully mocked Playwright page object."""
    page = MagicMock()
    page.title.return_value = "Test Page"
    page.inner_text.return_value = "Hello World"
    page.screenshot.return_value = b"\x89PNG\x00fake-screenshot-data"

    response = MagicMock()
    response.status = 200
    page.goto.return_value = response

    page.click.return_value = None
    page.get_by_text.return_value = MagicMock()
    page.fill.return_value = None
    page.type.return_value = None
    page.eval_on_selector_all.return_value = []

    return page


def _make_mock_session(page=None):
    """Create a mocked _BrowserSession whose .page returns a mock page."""
    if page is None:
        page = _make_mock_page()
    session = MagicMock()
    type(session).page = PropertyMock(return_value=page)
    return session


def _make_import_error_session():
    """Create a session whose .page raises ImportError."""
    session = MagicMock()
    type(session).page = PropertyMock(
        side_effect=ImportError(
            "playwright not installed. Install with: uv sync --extra browser"
        )
    )
    return session


# ---------------------------------------------------------------------------
# TestBrowserNavigateTool
# ---------------------------------------------------------------------------


class TestBrowserNavigateTool:
    def test_spec_name_and_category(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        assert tool.spec.name == "browser_navigate"
        assert tool.spec.category == "browser"

    def test_spec_requires_url_parameter(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        assert "url" in tool.spec.parameters["properties"]
        assert "url" in tool.spec.parameters["required"]

    def test_spec_has_wait_for_parameter(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        assert "wait_for" in tool.spec.parameters["properties"]

    def test_spec_required_capabilities(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        assert "network:fetch" in tool.spec.required_capabilities

    def test_tool_id(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        assert tool.tool_id == "browser_navigate"

    def test_execute_no_url(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        result = tool.execute(url="")
        assert result.success is False
        assert "No URL" in result.content

    def test_execute_no_url_param(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        result = tool.execute()
        assert result.success is False
        assert "No URL" in result.content

    def test_execute_playwright_not_installed(self):
        from alp.tools.browser import BrowserNavigateTool

        session = _make_import_error_session()
        with patch("alp.tools.browser._session", session):
            tool = BrowserNavigateTool()
            result = tool.execute(url="https://example.com")
        assert result.success is False
        assert "playwright not installed" in result.content

    def test_execute_ssrf_blocked(self):
        from alp.tools.browser import BrowserNavigateTool

        mock_ssrf_module = MagicMock()
        mock_ssrf_module.check_ssrf.return_value = (
            "Blocked host: 169.254.169.254 (cloud metadata endpoint)"
        )
        with patch.dict(
            "sys.modules",
            {"alp.security.ssrf": mock_ssrf_module},
        ):
            tool = BrowserNavigateTool()
            result = tool.execute(url="http://169.254.169.254/latest/meta-data/")

        assert result.success is False
        assert "SSRF blocked" in result.content

    def test_execute_ssrf_check_is_not_bypassable(self):
        """The SSRF check must never be silently skipped (#225/#467).

        ``check_ssrf`` has a pure-Python implementation and is always
        reachable, so no import failure can disable SSRF protection. Here a
        real blocked URL is rejected even though navigation would otherwise
        succeed, proving the check runs unconditionally.
        """
        from alp.tools.browser import BrowserNavigateTool

        mock_ssrf_module = MagicMock()
        mock_ssrf_module.check_ssrf.return_value = (
            "URL resolves to private IP: 127.0.0.1"
        )
        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            with patch.dict(
                "sys.modules",
                {"alp.security.ssrf": mock_ssrf_module},
            ):
                tool = BrowserNavigateTool()
                result = tool.execute(url="http://127.0.0.1:8080/admin")

        # Blocked — the check ran and was honored, not skipped.
        assert result.success is False
        assert "SSRF blocked" in result.content

    def test_execute_allows_public_url(self):
        """The always-on SSRF check must not break legitimate navigation."""
        from alp.tools.browser import BrowserNavigateTool

        mock_ssrf_module = MagicMock()
        mock_ssrf_module.check_ssrf.return_value = None  # public URL, allowed
        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            with patch.dict(
                "sys.modules",
                {"alp.security.ssrf": mock_ssrf_module},
            ):
                tool = BrowserNavigateTool()
                result = tool.execute(url="https://example.com")

        assert result.success is True

    def test_execute_success(self):
        from alp.tools.browser import BrowserNavigateTool

        page = _make_mock_page()
        page.title.return_value = "Example Domain"
        page.inner_text.return_value = "Example page content"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserNavigateTool()
            result = tool.execute(url="https://example.com")

        assert result.success is True
        assert "Example Domain" in result.content
        assert "Example page content" in result.content
        assert result.metadata["url"] == "https://example.com"
        assert result.metadata["title"] == "Example Domain"
        assert result.metadata["status"] == 200

    def test_execute_with_wait_for(self):
        from alp.tools.browser import BrowserNavigateTool

        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserNavigateTool()
            tool.execute(url="https://example.com", wait_for="networkidle")

        page.goto.assert_called_once_with(
            "https://example.com", wait_until="networkidle"
        )

    def test_execute_invalid_wait_for_defaults_to_load(self):
        from alp.tools.browser import BrowserNavigateTool

        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserNavigateTool()
            tool.execute(url="https://example.com", wait_for="invalid")

        page.goto.assert_called_once_with("https://example.com", wait_until="load")

    def test_execute_content_truncation(self):
        from alp.tools.browser import BrowserNavigateTool

        page = _make_mock_page()
        page.inner_text.return_value = "x" * 6000
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserNavigateTool()
            result = tool.execute(url="https://example.com")

        assert result.success is True
        assert "[Content truncated]" in result.content

    def test_execute_navigation_error(self):
        from alp.tools.browser import BrowserNavigateTool

        page = _make_mock_page()
        page.goto.side_effect = Exception("net::ERR_NAME_NOT_RESOLVED")
        session = _make_mock_session(page)

        with (
            patch("alp.security.ssrf.check_ssrf", return_value=None),
            patch("alp.tools.browser._session", session),
        ):
            tool = BrowserNavigateTool()
            result = tool.execute(url="https://nonexistent.example")

        assert result.success is False
        assert "Navigation error" in result.content

    def test_to_openai_function(self):
        from alp.tools.browser import BrowserNavigateTool

        tool = BrowserNavigateTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "browser_navigate"
        assert "url" in fn["function"]["parameters"]["properties"]


# ---------------------------------------------------------------------------
# TestBrowserClickTool
# ---------------------------------------------------------------------------


class TestBrowserClickTool:
    def test_spec_name_and_category(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        assert tool.spec.name == "browser_click"
        assert tool.spec.category == "browser"

    def test_spec_advertises_selector_and_aliases(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        properties = tool.spec.parameters["properties"]
        assert {"selector", "target", "text", "element", "query"} <= set(properties)
        assert "required" not in tool.spec.parameters
        assert tool.spec.parameters["anyOf"] == [
            {"required": ["selector"]},
            {"required": ["target"]},
            {"required": ["text"]},
            {"required": ["element"]},
            {"required": ["query"]},
        ]

    def test_spec_has_by_text_parameter(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        assert "by_text" in tool.spec.parameters["properties"]

    def test_tool_id(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        assert tool.tool_id == "browser_click"

    def test_execute_no_selector(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        result = tool.execute(selector="")
        assert result.success is False
        assert "No selector" in result.content

    def test_execute_no_selector_param(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        result = tool.execute()
        assert result.success is False
        assert "No selector" in result.content

    def test_resolver_skips_hidden_duplicate_match(self):
        from alp.tools.browser import BrowserClickTool

        class Match:
            def __init__(self, *, visible=True, enabled=True):
                self.visible = visible
                self.enabled = enabled
                self.clicked = False

            def is_visible(self):
                return self.visible

            def is_enabled(self):
                return self.enabled

            def click(self, **_kwargs):
                self.clicked = True

        class Locator:
            def __init__(self, matches):
                self.matches = matches

            def count(self):
                return len(self.matches)

            def nth(self, index):
                return self.matches[index]

        hidden = Match(visible=False)
        visible = Match()
        empty = Locator([])
        duplicate = Locator([hidden, visible])
        frame = MagicMock(url="https://example.com")
        frame.locator.return_value = duplicate
        frame.get_by_text.return_value = empty
        frame.get_by_role.return_value = empty
        page = MagicMock(frames=[frame])

        strategy = BrowserClickTool()._resolve_and_click(page, ".save", False)

        assert strategy == "css"
        assert hidden.clicked is False
        assert visible.clicked is True

    def test_resolver_applies_ordinal_after_actionability_filter(self):
        from alp.tools.browser import BrowserClickTool

        class Match:
            def __init__(self, *, visible=True):
                self.visible = visible
                self.clicked = False

            def is_visible(self):
                return self.visible

            def is_enabled(self):
                return True

            def click(self, **_kwargs):
                self.clicked = True

        class Locator:
            def __init__(self, matches):
                self.matches = matches

            def count(self):
                return len(self.matches)

            def nth(self, index):
                return self.matches[index]

        hidden = Match(visible=False)
        first_visible = Match()
        second_visible = Match()
        duplicate = Locator([hidden, first_visible, second_visible])
        empty = Locator([])
        frame = MagicMock(url="https://example.com")
        frame.get_by_text.return_value = duplicate
        frame.get_by_role.return_value = empty
        page = MagicMock(frames=[frame])

        strategy = BrowserClickTool()._resolve_and_click(page, "first save", True)

        assert strategy == "text-exact"
        assert hidden.clicked is False
        assert first_visible.clicked is True
        assert second_visible.clicked is False

    def test_resolver_clicks_fourth_actionable_role_match(self):
        from alp.tools.browser import BrowserClickTool

        class Match:
            def __init__(self):
                self.clicked = False

            def is_visible(self):
                return True

            def is_enabled(self):
                return True

            def click(self, **_kwargs):
                self.clicked = True

        class Locator:
            def __init__(self, matches=()):
                self.matches = list(matches)

            def count(self):
                return len(self.matches)

            def nth(self, index):
                return self.matches[index]

        buttons = [Match() for _ in range(4)]
        empty = Locator()
        frame = MagicMock(url="https://example.com")
        frame.get_by_text.return_value = empty
        frame.get_by_role.side_effect = lambda role, name: (
            Locator(buttons) if role == "button" and name.search("Save") else empty
        )
        page = MagicMock(frames=[frame])

        strategy = BrowserClickTool()._resolve_and_click(
            page, "fourth save button", True
        )

        assert strategy == "role-button"
        assert [match.clicked for match in buttons] == [False, False, False, True]

    def test_every_supported_ordinal_is_a_description_stopword(self):
        from alp.tools.browser import BrowserClickTool

        assert set(BrowserClickTool._ORDINALS) <= BrowserClickTool._DESC_STOPWORDS

    def test_execute_playwright_not_installed(self):
        from alp.tools.browser import BrowserClickTool

        session = _make_import_error_session()
        with patch("alp.tools.browser._session", session):
            tool = BrowserClickTool()
            result = tool.execute(selector="#btn")
        assert result.success is False
        assert "playwright not installed" in result.content

    def test_execute_click_by_css(self):
        from alp.tools.browser import BrowserClickTool

        page = _make_mock_page()
        page.frames = [page]
        match = MagicMock()
        match.is_visible.return_value = True
        match.is_enabled.return_value = True
        page.locator.return_value.count.return_value = 1
        page.locator.return_value.nth.return_value = match
        page.get_by_text.return_value.count.return_value = 0
        page.get_by_role.return_value.count.return_value = 0
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserClickTool()
            result = tool.execute(selector="#submit-btn")

        assert result.success is True
        assert "Clicked element" in result.content
        match.click.assert_called_once_with(timeout=8000)
        assert result.metadata["selector"] == "#submit-btn"
        assert result.metadata["by_text"] is False

    def test_execute_click_by_text(self):
        from alp.tools.browser import BrowserClickTool

        page = _make_mock_page()
        page.frames = [page]
        match = MagicMock()
        match.is_visible.return_value = True
        match.is_enabled.return_value = True
        page.get_by_text.return_value.count.return_value = 1
        page.get_by_text.return_value.nth.return_value = match
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserClickTool()
            result = tool.execute(selector="Sign In", by_text=True)

        assert result.success is True
        assert page.get_by_text.call_count >= 1
        match.click.assert_called_once_with(timeout=8000)
        assert result.metadata["by_text"] is True

    def test_execute_click_error(self):
        from alp.tools.browser import BrowserClickTool

        page = _make_mock_page()
        page.frames = [page]
        match = MagicMock()
        match.is_visible.return_value = True
        match.is_enabled.return_value = True
        match.click.side_effect = Exception("Element not found")
        page.locator.return_value.count.return_value = 1
        page.locator.return_value.nth.return_value = match
        page.get_by_text.return_value.count.return_value = 0
        page.get_by_role.return_value.count.return_value = 0
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserClickTool()
            result = tool.execute(selector="#nonexistent")

        assert result.success is False
        assert "Click error" in result.content

    def test_to_openai_function(self):
        from alp.tools.browser import BrowserClickTool

        tool = BrowserClickTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "browser_click"


# ---------------------------------------------------------------------------
# TestBrowserTypeTool
# ---------------------------------------------------------------------------


class TestBrowserTypeTool:
    def test_spec_name_and_category(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        assert tool.spec.name == "browser_type"
        assert tool.spec.category == "browser"

    def test_spec_requires_selector_and_text(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        assert "selector" in tool.spec.parameters["properties"]
        assert "text" in tool.spec.parameters["properties"]
        assert "selector" in tool.spec.parameters["required"]
        assert "text" in tool.spec.parameters["required"]

    def test_spec_has_clear_parameter(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        assert "clear" in tool.spec.parameters["properties"]

    def test_tool_id(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        assert tool.tool_id == "browser_type"

    def test_execute_no_selector(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        result = tool.execute(selector="", text="hello")
        assert result.success is False
        assert "No selector" in result.content

    def test_execute_no_text(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        result = tool.execute(selector="#input", text="")
        assert result.success is False
        assert "No text" in result.content

    def test_execute_no_params(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        result = tool.execute()
        assert result.success is False

    def test_execute_playwright_not_installed(self):
        from alp.tools.browser import BrowserTypeTool

        session = _make_import_error_session()
        with patch("alp.tools.browser._session", session):
            tool = BrowserTypeTool()
            result = tool.execute(selector="#input", text="hello")
        assert result.success is False
        assert "playwright not installed" in result.content

    def test_execute_fill_clear_true(self):
        from alp.tools.browser import BrowserTypeTool

        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserTypeTool()
            result = tool.execute(selector="#search", text="query", clear=True)

        assert result.success is True
        page.fill.assert_called_once_with("#search", "query")
        page.type.assert_not_called()
        assert result.metadata["selector"] == "#search"

    def test_execute_fill_default_clear(self):
        """Default clear=True should use page.fill()."""
        from alp.tools.browser import BrowserTypeTool

        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserTypeTool()
            result = tool.execute(selector="#search", text="query")

        assert result.success is True
        page.fill.assert_called_once_with("#search", "query")

    def test_execute_type_clear_false(self):
        from alp.tools.browser import BrowserTypeTool

        page = _make_mock_page()
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserTypeTool()
            result = tool.execute(selector="#search", text="query", clear=False)

        assert result.success is True
        page.type.assert_called_once_with("#search", "query")
        page.fill.assert_not_called()

    def test_execute_type_error(self):
        from alp.tools.browser import BrowserTypeTool

        page = _make_mock_page()
        page.fill.side_effect = Exception("Element not editable")
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserTypeTool()
            result = tool.execute(selector="#readonly", text="hello")

        assert result.success is False
        assert "Type error" in result.content

    def test_to_openai_function(self):
        from alp.tools.browser import BrowserTypeTool

        tool = BrowserTypeTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "browser_type"


# ---------------------------------------------------------------------------
# TestBrowserScreenshotTool
# ---------------------------------------------------------------------------


class TestBrowserScreenshotTool:
    def test_spec_name_and_category(self):
        from alp.tools.browser import BrowserScreenshotTool

        tool = BrowserScreenshotTool()
        assert tool.spec.name == "browser_screenshot"
        assert tool.spec.category == "browser"

    def test_spec_has_path_and_full_page(self):
        from alp.tools.browser import BrowserScreenshotTool

        tool = BrowserScreenshotTool()
        props = tool.spec.parameters["properties"]
        assert "path" in props
        assert "full_page" in props

    def test_spec_no_required_params(self):
        from alp.tools.browser import BrowserScreenshotTool

        tool = BrowserScreenshotTool()
        assert "required" not in tool.spec.parameters

    def test_tool_id(self):
        from alp.tools.browser import BrowserScreenshotTool

        tool = BrowserScreenshotTool()
        assert tool.tool_id == "browser_screenshot"

    def test_execute_playwright_not_installed(self):
        from alp.tools.browser import BrowserScreenshotTool

        session = _make_import_error_session()
        with patch("alp.tools.browser._session", session):
            tool = BrowserScreenshotTool()
            result = tool.execute()
        assert result.success is False
        assert "playwright not installed" in result.content

    def test_execute_screenshot_basic(self):
        from alp.tools.browser import BrowserScreenshotTool

        fake_png = b"\x89PNG\x00screenshot-data"
        page = _make_mock_page()
        page.screenshot.return_value = fake_png
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserScreenshotTool()
            result = tool.execute()

        assert result.success is True
        assert "Screenshot taken" in result.content
        assert "full page" not in result.content
        expected_b64 = base64.b64encode(fake_png).decode("utf-8")
        assert result.metadata["screenshot_base64"] == expected_b64
        page.screenshot.assert_called_once_with(full_page=False)

    def test_execute_screenshot_full_page(self):
        from alp.tools.browser import BrowserScreenshotTool

        page = _make_mock_page()
        page.screenshot.return_value = b"png-data"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserScreenshotTool()
            result = tool.execute(full_page=True)

        assert result.success is True
        assert "full page" in result.content
        page.screenshot.assert_called_once_with(full_page=True)

    def test_execute_screenshot_save_to_file(self, tmp_path):
        from alp.tools.browser import BrowserScreenshotTool

        fake_png = b"\x89PNGscreenshot"
        page = _make_mock_page()
        page.screenshot.return_value = fake_png
        session = _make_mock_session(page)

        save_path = str(tmp_path / "test_screenshot.png")

        with patch("alp.tools.browser._session", session):
            tool = BrowserScreenshotTool()
            result = tool.execute(path=save_path)

        assert result.success is True
        assert save_path in result.content
        # Verify file was written
        with open(save_path, "rb") as f:
            assert f.read() == fake_png

    def test_execute_screenshot_rejects_path_outside_allowed_dirs(self, tmp_path):
        from alp.tools.browser import BrowserScreenshotTool

        allowed = tmp_path / "allowed"
        allowed.mkdir()
        outside = tmp_path / "outside.png"
        page = _make_mock_page()
        page.screenshot.return_value = b"\x89PNGoutside"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserScreenshotTool(allowed_dirs=[str(allowed)])
            result = tool.execute(path=str(outside))

        assert result.success is False
        assert "outside allowed directories" in result.content
        assert not outside.exists()
        page.screenshot.assert_not_called()

    def test_execute_screenshot_rejects_sensitive_symlink_alias(self, tmp_path):
        from alp.tools.browser import BrowserScreenshotTool

        target = tmp_path / "notes.png"
        target.write_bytes(b"existing")
        alias = tmp_path / ".env"
        try:
            alias.symlink_to(target)
        except OSError:
            pytest.skip("filesystem does not permit creating symlinks")

        page = _make_mock_page()
        page.screenshot.return_value = b"\x89PNGnew"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            result = BrowserScreenshotTool(allowed_dirs=[str(tmp_path)]).execute(
                path=str(alias)
            )

        assert result.success is False
        assert "sensitive" in result.content.lower()
        assert target.read_bytes() == b"existing"
        page.screenshot.assert_not_called()

    @pytest.mark.parametrize(
        "name", [".git/hooks/pre-commit", ".GIT/config", "link/hooks/pre-commit"]
    )
    def test_execute_screenshot_never_writes_into_git(self, tmp_path, name):
        """Regression: only this writing tool still wrote into ``.git``."""
        from alp.tools.browser import BrowserScreenshotTool

        (tmp_path / ".git" / "hooks").mkdir(parents=True)
        (tmp_path / "link").symlink_to(tmp_path / ".git")
        page = _make_mock_page()

        with patch("alp.tools.browser._session", _make_mock_session(page)):
            tool = BrowserScreenshotTool(allowed_dirs=[str(tmp_path)])
            result = tool.execute(path=name)

        assert result.success is False
        assert "inside a .git directory" in result.content
        assert not (tmp_path / name).exists()
        page.screenshot.assert_not_called()

    def test_execute_screenshot_error(self):
        from alp.tools.browser import BrowserScreenshotTool

        page = _make_mock_page()
        page.screenshot.side_effect = Exception("Browser crashed")
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserScreenshotTool()
            result = tool.execute()

        assert result.success is False
        assert "Screenshot error" in result.content

    def test_to_openai_function(self):
        from alp.tools.browser import BrowserScreenshotTool

        tool = BrowserScreenshotTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "browser_screenshot"


# ---------------------------------------------------------------------------
# TestBrowserExtractTool
# ---------------------------------------------------------------------------


class TestBrowserExtractTool:
    def test_spec_name_and_category(self):
        from alp.tools.browser import BrowserExtractTool

        tool = BrowserExtractTool()
        assert tool.spec.name == "browser_extract"
        assert tool.spec.category == "browser"

    def test_spec_has_selector_and_extract_type(self):
        from alp.tools.browser import BrowserExtractTool

        tool = BrowserExtractTool()
        props = tool.spec.parameters["properties"]
        assert "selector" in props
        assert "extract_type" in props

    def test_tool_id(self):
        from alp.tools.browser import BrowserExtractTool

        tool = BrowserExtractTool()
        assert tool.tool_id == "browser_extract"

    def test_execute_playwright_not_installed(self):
        from alp.tools.browser import BrowserExtractTool

        session = _make_import_error_session()
        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute()
        assert result.success is False
        assert "playwright not installed" in result.content

    def test_execute_invalid_extract_type(self):
        from alp.tools.browser import BrowserExtractTool

        tool = BrowserExtractTool()
        result = tool.execute(extract_type="images")
        assert result.success is False
        assert "Invalid extract_type" in result.content

    def test_execute_extract_text(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.inner_text.return_value = "Page text content here"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(extract_type="text")

        assert result.success is True
        assert result.content == "Page text content here"
        page.inner_text.assert_called_with("body")
        assert result.metadata["extract_type"] == "text"

    def test_execute_extract_text_custom_selector(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.inner_text.return_value = "Article content"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(selector="#article", extract_type="text")

        assert result.success is True
        page.inner_text.assert_called_with("#article")
        assert result.metadata["selector"] == "#article"

    def test_execute_extract_text_default(self):
        """Default extract_type should be 'text'."""
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.inner_text.return_value = "Default text"
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute()

        assert result.success is True
        assert result.content == "Default text"

    def test_execute_extract_text_truncation(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.inner_text.return_value = "a" * 12000
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(extract_type="text")

        assert result.success is True
        assert "[Content truncated]" in result.content
        # Content should be truncated at 10000 + truncation notice
        assert len(result.content) < 11000

    def test_execute_extract_links(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.eval_on_selector_all.return_value = [
            {"href": "https://example.com/page1", "text": "Page 1"},
            {"href": "https://example.com/page2", "text": "Page 2"},
        ]
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(extract_type="links")

        assert result.success is True
        assert "[Page 1](https://example.com/page1)" in result.content
        assert "[Page 2](https://example.com/page2)" in result.content
        assert result.metadata["num_links"] == 2

    def test_execute_extract_links_empty(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.eval_on_selector_all.return_value = []
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(extract_type="links")

        assert result.success is True
        assert result.content == "No links found."
        assert result.metadata["num_links"] == 0

    def test_execute_extract_tables(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.eval_on_selector_all.return_value = [
            "Name\tAge\nAlice\t30",
            "City\tCountry\nNYC\tUSA",
        ]
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(extract_type="tables")

        assert result.success is True
        assert "Alice" in result.content
        assert "NYC" in result.content
        assert result.metadata["num_tables"] == 2

    def test_execute_extract_tables_empty(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.eval_on_selector_all.return_value = []
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(extract_type="tables")

        assert result.success is True
        assert result.content == "No tables found."

    def test_execute_extract_error(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.inner_text.side_effect = Exception("Selector not found")
        session = _make_mock_session(page)

        with patch("alp.tools.browser._session", session):
            tool = BrowserExtractTool()
            result = tool.execute(selector="#missing", extract_type="text")

        assert result.success is False
        assert "Extract error" in result.content

    def test_to_openai_function(self):
        from alp.tools.browser import BrowserExtractTool

        tool = BrowserExtractTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "browser_extract"


# ---------------------------------------------------------------------------
# TestBrowserSession
# ---------------------------------------------------------------------------


class TestBrowserSession:
    def test_session_close_resets_state(self):
        from alp.tools.browser import _BrowserSession

        session = _BrowserSession()
        session._playwright = MagicMock()
        session._browser = MagicMock()
        session._page = MagicMock()

        session._close()

        assert session._playwright is None
        assert session._browser is None
        assert session._page is None

    def test_session_close_noop_when_not_initialized(self):
        from alp.tools.browser import _BrowserSession

        session = _BrowserSession()
        # Should not raise
        session.close()
        assert session._playwright is None

    def test_session_ensure_browser_import_error(self):
        from alp.tools.browser import _BrowserSession

        session = _BrowserSession()

        import builtins

        original_import = builtins.__import__

        def _mock_import(name, *args, **kwargs):
            if "playwright" in name:
                raise ImportError("No module named 'playwright'")
            return original_import(name, *args, **kwargs)

        with patch.object(builtins, "__import__", side_effect=_mock_import):
            with pytest.raises(ImportError, match="playwright not installed"):
                session._ensure_browser()

    def test_session_page_reuses_existing(self):
        from alp.tools.browser import _BrowserSession

        session = _BrowserSession()
        mock_page = MagicMock()
        session._page = mock_page

        # _ensure_browser should not re-create if page exists
        session._ensure_browser()
        assert session._page is mock_page


# ---------------------------------------------------------------------------
# One browser thread
# ---------------------------------------------------------------------------


class _FakePlaywright:
    """Playwright's sync API as far as the tools use it.

    Every object raises when a thread other than the one that started
    Playwright uses it. The browser is a real process with a child.
    """

    def __init__(self) -> None:
        self.runs: list[_FakeBrowser] = []
        self.launch_error: Exception | None = None
        self.launch_waits_for: threading.Event | None = None
        self.launching = threading.Event()
        self.visited: list[str] = []
        self.release = threading.Event()

    # sync_playwright() and its .start()
    def __call__(self):
        return self

    def start(self):
        here = threading.get_ident()
        if any(run.owner == here and not run.stopped for run in self.runs):
            raise RuntimeError("Playwright already runs on this thread")
        self.runs.append(_FakeBrowser(self, here))
        return self.runs[-1]


class _FakeBrowser:
    """One started Playwright, its browser and its page."""

    url = "https://example.com/"
    _SLEEP = "import time; time.sleep(600)"
    _TREE = (
        "import subprocess, sys, time; "
        f"child = subprocess.Popen([sys.executable, '-c', {_SLEEP!r}]); "
        "print(child.pid, flush=True); time.sleep(600)"
    )

    def __init__(self, playwright, owner) -> None:
        self.playwright, self.owner, self.stopped = playwright, owner, False
        self.processes: list[psutil.Process] = []
        self.chromium = self.keyboard = self
        self.connected = True
        self.on_crash = None

    def _check(self) -> None:
        if threading.get_ident() != self.owner:
            raise RuntimeError("Cannot switch to a different thread")

    def alive(self) -> list[psutil.Process]:
        return psutil.wait_procs(self.processes, timeout=5)[1]

    def stop(self) -> None:
        self._check()
        self.close()
        self.stopped = True

    def close(self) -> None:
        self._check()
        for process in self.processes:
            with contextlib.suppress(psutil.Error):
                process.kill()

    def launch(self, headless, timeout):
        self._check()
        if self.playwright.launch_error:
            raise self.playwright.launch_error
        waits_for = self.playwright.launch_waits_for
        self.playwright.launching.set()
        if waits_for:
            waits_for.wait(60)
        main = subprocess.Popen(
            [sys.executable, "-c", self._TREE], stdout=subprocess.PIPE, text=True
        )
        child = int(main.stdout.readline())
        main.stdout.close()
        self.processes = [psutil.Process(main.pid), psutil.Process(child)]
        return self

    def new_browser_cdp_session(self):
        return self

    def send(self, method):
        self._check()
        assert method == "SystemInfo.getProcessInfo"
        browser, renderer = self.processes
        return {
            "processInfo": [
                {"type": "renderer", "id": renderer.pid},
                {"type": "browser", "id": browser.pid},
            ]
        }

    # The page
    def new_page(self, service_workers):
        return self

    def set_default_timeout(self, timeout) -> None:
        self._check()

    def route(self, pattern, handler) -> None:
        self._check()

    def on(self, event, handler) -> None:
        assert event == "crash"
        self.on_crash = handler

    def is_connected(self) -> bool:
        return self.connected

    def goto(self, url, wait_until=None):
        self._check()
        self.url = url
        if url.endswith("/quits"):
            self.connected = False
        if url.endswith("/crashes"):
            self.on_crash(self)
        if url.endswith(("/quits", "/crashes")):
            raise RuntimeError("Target page, context or browser has been closed")
        if url.endswith("/waits"):
            self.playwright.release.wait(60)
        self.playwright.visited.append(url)
        if url.endswith(("/hangs", "/slow")):
            raise TimeoutError("Timeout 20000ms exceeded")

    def up(self, key) -> None:
        self._check()
        if self.url.endswith("/hangs"):
            # Playwright answers only when the browser is gone.
            psutil.wait_procs(self.processes[:1], timeout=60)
            raise RuntimeError("Target page, context or browser has been closed")

    def title(self) -> str:
        self._check()
        return "Title"

    def inner_text(self, selector) -> str:
        self._check()
        return "text"


class TestBrowserThread:
    @pytest.fixture
    def playwright(self, monkeypatch):
        from alp.tools import browser

        fake = _FakePlaywright()
        module = SimpleNamespace(sync_playwright=fake)
        monkeypatch.setitem(sys.modules, "playwright", SimpleNamespace(sync_api=module))
        monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
        monkeypatch.setattr(browser, "_session", browser._BrowserSession())
        monkeypatch.setattr("alp.security.ssrf.check_ssrf", lambda url: None)
        yield fake
        fake.release.set()
        browser._session.close()
        for run in fake.runs:
            assert not run.alive()

    @staticmethod
    def _wait_until(condition):
        deadline = time.monotonic() + 60
        while not condition():
            assert time.monotonic() < deadline
            time.sleep(0.01)

    @staticmethod
    def _navigate(limit):
        from alp.tools import browser

        class Navigate(browser.BrowserNavigateTool):
            @property
            def spec(self):
                spec = super().spec
                spec.timeout_seconds = limit
                return spec

        return Navigate()

    @staticmethod
    def _call(executor, name, **arguments):
        from alp.core.types import ToolCall
        from alp.tools._stubs import ORIGIN_SYSTEM

        call = ToolCall(id="1", name=name, arguments=json.dumps(arguments))
        return executor.execute(call, origin=ORIGIN_SYSTEM)

    def test_calls_from_any_worker_share_one_session(self, playwright):
        from alp.tools import browser
        from alp.tools._stubs import ToolExecutor

        executor = ToolExecutor(
            [browser.BrowserNavigateTool(), browser.BrowserExtractTool()]
        )
        # More calls than the executor has workers.
        for _ in range(10):
            opened = self._call(executor, "browser_navigate", url="https://a.example/")
            read = self._call(executor, "browser_extract")
            assert opened.success, opened.content
            assert read.success, read.content
        assert len(playwright.runs) == 1

        browser._session.close()  # from this thread, which did not start it
        assert playwright.runs[0].stopped

    def test_a_page_that_hangs_costs_one_call(self, playwright):
        """Regression: every later browser call failed until a restart."""
        from alp.tools._stubs import ToolExecutor

        patient = ToolExecutor([self._navigate(60)])
        opened = self._call(patient, "browser_navigate", url="https://a.example/")
        assert opened.success, opened.content
        hung = self._call(
            ToolExecutor([self._navigate(3)]),
            "browser_navigate",
            url="https://a.example/hangs",
        )
        assert hung.success is False
        assert hung.metadata["status"] == "timeout"
        assert "the browser was closed" in hung.content
        assert "Open the page again" in hung.content

        for _ in range(2):
            opened = self._call(patient, "browser_navigate", url="https://a.example/")
            assert opened.success, opened.content
        first, second = playwright.runs
        assert first.owner != second.owner
        assert [process.is_running() for process in second.processes] == [True, True]
        # The old browser is gone with its child, and its thread has ended.
        assert not first.alive()
        self._wait_until(
            lambda: (
                first.owner not in {thread.ident for thread in threading.enumerate()}
            )
        )
        assert first.stopped

    @pytest.mark.parametrize("page", ["quits", "crashes"])
    def test_a_browser_that_ends_by_itself_is_replaced(self, playwright, page):
        """Regression: the session kept the dead page for every later call."""
        navigate = self._navigate(60)
        ended = navigate.execute(url=f"https://a.example/{page}")
        assert ended.success is False

        opened = navigate.execute(url="https://a.example/")
        assert opened.success, opened.content
        first, second = playwright.runs
        assert first.stopped and not second.stopped

    def test_reading_after_the_browser_ended_says_so(self, playwright):
        from alp.tools import browser

        navigate = self._navigate(60)
        assert navigate.execute(url="https://a.example/").success
        playwright.runs[0].connected = False

        read = browser.BrowserExtractTool().execute()
        assert read.success is False
        assert "stopped by itself. Open the page again" in read.content
        assert navigate.execute(url="https://a.example/").success

    def test_a_slow_page_keeps_the_browser(self, playwright):
        navigate = self._navigate(60)
        slow = navigate.execute(url="https://a.example/slow")
        assert "Timeout 20000ms exceeded" in slow.content
        assert navigate.execute(url="https://a.example/").success
        assert len(playwright.runs) == 1

    def test_a_call_that_waits_for_a_hung_page_does_not_run(self, playwright):
        from alp.tools import browser

        results = {}

        def call(name):
            url = f"https://a.example/{name}"
            results[name] = self._navigate(60).execute(url=url)

        hung = threading.Thread(target=call, args=("hangs",))
        hung.start()
        self._wait_until(lambda: playwright.visited)
        thread = browser._BROWSER_THREAD
        queued = threading.Thread(target=call, args=("next",))
        queued.start()
        self._wait_until(lambda: thread._queue.qsize())
        thread.drop()
        hung.join(60)
        queued.join(60)

        assert results["next"].success is False
        assert "an earlier action did not finish" in results["next"].content
        assert "status" not in results["next"].metadata
        assert playwright.visited == ["https://a.example/hangs"]

    def test_a_call_that_gives_up_its_turn_does_not_run_late(self, playwright):
        from alp.tools import browser

        first = threading.Thread(
            target=self._navigate(60).execute, kwargs={"url": "https://a.example/waits"}
        )
        first.start()
        self._wait_until(
            lambda: playwright.runs and playwright.runs[0].url.endswith("/waits")
        )
        queued = self._navigate(0.2).execute(url="https://a.example/queued")
        assert queued.success is False
        assert "still busy" in queued.content

        playwright.release.set()
        first.join(60)
        browser._session.close()
        assert playwright.visited == ["https://a.example/waits"]
        assert len(playwright.runs) == 1

    def test_a_browser_that_starts_too_late_is_closed(self, playwright):
        late = playwright.launch_waits_for = threading.Event()
        result = self._navigate(3).execute(url="https://a.example/late")
        assert result.metadata["status"] == "timeout"
        assert playwright.launching.wait(60)
        playwright.launch_waits_for = None
        assert self._navigate(60).execute(url="https://a.example/").success

        late.set()
        first, _ = playwright.runs
        self._wait_until(lambda: first.stopped)
        assert first.processes and not first.alive()
        assert playwright.visited == ["https://a.example/"]

    def test_a_failed_launch_can_be_tried_again(self, playwright):
        from alp.tools import browser

        playwright.launch_error = RuntimeError("Executable doesn't exist")
        for _ in range(2):
            result = browser.BrowserNavigateTool().execute(url="https://a.example/")
            assert "Executable doesn't exist" in result.content
        playwright.launch_error = None
        assert browser.BrowserNavigateTool().execute(url="https://a.example/").success


# ---------------------------------------------------------------------------
# TestRegistryIntegration
# ---------------------------------------------------------------------------


class TestRegistryIntegration:
    def test_all_tools_registered(self):
        # Registration happens at import time via @ToolRegistry.register.
        # Other test modules may clear the registry, so re-register if needed.
        from alp.tools.browser import (
            BrowserClickTool,
            BrowserExtractTool,
            BrowserNavigateTool,
            BrowserScreenshotTool,
            BrowserTypeTool,
        )

        tools = {
            "browser_navigate": BrowserNavigateTool,
            "browser_click": BrowserClickTool,
            "browser_type": BrowserTypeTool,
            "browser_screenshot": BrowserScreenshotTool,
            "browser_extract": BrowserExtractTool,
        }
        for key, cls in tools.items():
            if not ToolRegistry.contains(key):
                ToolRegistry.register_value(key, cls)

        assert ToolRegistry.contains("browser_navigate")
        assert ToolRegistry.contains("browser_click")
        assert ToolRegistry.contains("browser_type")
        assert ToolRegistry.contains("browser_screenshot")
        assert ToolRegistry.contains("browser_extract")

    def test_module_exports(self):
        from alp.tools.browser import __all__

        assert "BrowserNavigateTool" in __all__
        assert "BrowserClickTool" in __all__
        assert "BrowserTypeTool" in __all__
        assert "BrowserScreenshotTool" in __all__
        assert "BrowserExtractTool" in __all__


# ---------------------------------------------------------------------------
# SSRF through redirects and subresources
# ---------------------------------------------------------------------------


def _ssrf_for(private_url: str):
    """A check_ssrf that blocks exactly *private_url*."""

    def check(url: str):
        return (
            "URL resolves to private IP: 169.254.169.254"
            if url == private_url
            else None
        )

    return check


class TestBrowserRedirectSSRF:
    METADATA = "http://169.254.169.254/latest/meta-data/"

    def test_navigate_refuses_page_reached_by_redirect(self):
        from alp.tools.browser import BrowserNavigateTool

        page = _make_mock_page()
        page.url = self.METADATA  # public URL 302'd here
        page.inner_text.return_value = "ami-id instance-id iam/"
        session = _make_mock_session(page)

        with (
            patch("alp.security.ssrf.check_ssrf", side_effect=_ssrf_for(self.METADATA)),
            patch("alp.tools.browser._session", session),
        ):
            result = BrowserNavigateTool().execute(url="https://public.example.com/r")

        assert result.success is False
        assert "SSRF blocked after redirect" in result.content
        assert "ami-id" not in result.content
        page.goto.assert_called_with("about:blank")

    def test_extract_refuses_private_page(self):
        from alp.tools.browser import BrowserExtractTool

        page = _make_mock_page()
        page.url = self.METADATA
        page.inner_text.return_value = "secret-token"
        session = _make_mock_session(page)

        with (
            patch("alp.security.ssrf.check_ssrf", side_effect=_ssrf_for(self.METADATA)),
            patch("alp.tools.browser._session", session),
        ):
            result = BrowserExtractTool().execute(extract_type="text")

        assert result.success is False
        assert "secret-token" not in result.content
        page.inner_text.assert_not_called()

    def test_screenshot_refuses_private_page(self):
        from alp.tools.browser import BrowserScreenshotTool

        page = _make_mock_page()
        page.url = self.METADATA
        session = _make_mock_session(page)

        with (
            patch("alp.security.ssrf.check_ssrf", side_effect=_ssrf_for(self.METADATA)),
            patch("alp.tools.browser._session", session),
        ):
            result = BrowserScreenshotTool(allowed_dirs=[]).execute()

        assert result.success is False
        page.screenshot.assert_not_called()

    @pytest.mark.parametrize(
        ("url", "aborted"),
        [
            ("http://169.254.169.254/latest/meta-data/", True),
            ("https://cdn.example.com/app.js", False),
            ("data:text/plain,hi", False),
        ],
    )
    def test_route_guard_aborts_private_requests(self, url, aborted):
        from alp.tools.browser import _block_private_requests

        route = MagicMock()
        route.request.url = url
        with patch(
            "alp.security.ssrf.check_ssrf", side_effect=_ssrf_for(self.METADATA)
        ):
            _block_private_requests(route)

        if aborted:
            route.abort.assert_called_once_with("blockedbyclient")
            route.continue_.assert_not_called()
        else:
            route.continue_.assert_called_once_with()
            route.abort.assert_not_called()

    def test_session_installs_route_guard_and_blocks_service_workers(self):
        import sys
        import types

        from alp.tools.browser import _block_private_requests, _BrowserSession

        playwright = MagicMock()
        browser = playwright.chromium.launch.return_value
        page = browser.new_page.return_value
        fake_api = types.ModuleType("playwright.sync_api")
        fake_api.sync_playwright = MagicMock(
            return_value=MagicMock(start=MagicMock(return_value=playwright))
        )
        with patch.dict(
            sys.modules,
            {
                "playwright": types.ModuleType("playwright"),
                "playwright.sync_api": fake_api,
            },
        ):
            session = _BrowserSession()
            assert session.page is page

        browser.new_page.assert_called_once_with(service_workers="block")
        page.route.assert_called_once_with("**/*", _block_private_requests)
