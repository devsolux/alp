"""Tests for browser_axtree tool."""

from unittest.mock import MagicMock, PropertyMock, patch

import pytest

from alp.tools.browser_axtree import BrowserAXTreeTool

SNAPSHOT = (
    '- heading "Welcome" [level=1]\n'
    '- link "Click me":\n'
    "  - /url: https://example.com\n"
    '- textbox "Search"'
)


def _make_mock_page(snapshot=SNAPSHOT):
    # Playwright has no ``page.accessibility`` any more.
    page = MagicMock(spec=["url", "goto", "locator"])
    page.url = "https://example.com/"
    page.locator.return_value.aria_snapshot.return_value = snapshot
    return page


def _make_mock_session(page=None):
    if page is None:
        page = _make_mock_page()
    session = MagicMock()
    type(session).page = PropertyMock(return_value=page)
    return session


class TestBrowserAXTreeTool:
    def test_instantiation(self) -> None:
        tool = BrowserAXTreeTool()
        assert tool.tool_id == "browser_axtree"
        assert tool.spec.name == "browser_axtree"

    def test_execute_returns_the_snapshot_of_the_body(self) -> None:
        page = _make_mock_page()
        with patch("alp.tools.browser_axtree._session", _make_mock_session(page)):
            result = BrowserAXTreeTool().execute()
        assert result.success is True
        assert result.content == SNAPSHOT
        page.locator.assert_called_once_with("body")
        page.locator.return_value.aria_snapshot.assert_called_once_with(depth=10)

    def test_execute_max_depth(self) -> None:
        page = _make_mock_page()
        with patch("alp.tools.browser_axtree._session", _make_mock_session(page)):
            result = BrowserAXTreeTool().execute(max_depth=2)
        assert result.success is True
        page.locator.return_value.aria_snapshot.assert_called_once_with(depth=2)

    @pytest.mark.parametrize("max_depth", [-1, "deep"])
    def test_execute_invalid_max_depth(self, max_depth) -> None:
        page = _make_mock_page()
        with patch("alp.tools.browser_axtree._session", _make_mock_session(page)):
            result = BrowserAXTreeTool().execute(max_depth=max_depth)
        assert result.success is False
        assert "positive integer" in result.content

    def test_execute_empty_snapshot(self) -> None:
        session = _make_mock_session(_make_mock_page(""))
        with patch("alp.tools.browser_axtree._session", session):
            result = BrowserAXTreeTool().execute()
        assert result.success is False
        assert "No accessibility tree" in result.content

    def test_refuses_a_page_that_a_redirect_landed_on_a_private_host(self) -> None:
        page = _make_mock_page("- text: ami-id")
        page.url = "http://169.254.169.254/latest/meta-data/"
        with (
            patch("alp.tools.browser_axtree._session", _make_mock_session(page)),
            patch("alp.security.ssrf.check_ssrf", return_value="private address"),
        ):
            result = BrowserAXTreeTool().execute()
        assert result.success is False
        assert "SSRF blocked" in result.content
        assert "ami-id" not in result.content
        page.goto.assert_called_once_with("about:blank")

    def test_playwright_not_installed(self) -> None:
        session = MagicMock()
        type(session).page = PropertyMock(
            side_effect=ImportError("playwright not installed")
        )
        with patch("alp.tools.browser_axtree._session", session):
            tool = BrowserAXTreeTool()
            result = tool.execute()
        assert result.success is False
        assert "playwright" in result.content.lower()

    def test_spec_category_and_capabilities(self) -> None:
        tool = BrowserAXTreeTool()
        assert tool.spec.category == "browser"
        assert "network:fetch" in tool.spec.required_capabilities

    def test_spec_has_max_depth_parameter(self) -> None:
        tool = BrowserAXTreeTool()
        props = tool.spec.parameters.get("properties", {})
        assert "max_depth" in props
        assert props["max_depth"]["type"] == "integer"

    def test_to_openai_function(self) -> None:
        tool = BrowserAXTreeTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "browser_axtree"

    def test_execute_snapshot_error(self) -> None:
        page = _make_mock_page()
        page.locator.return_value.aria_snapshot.side_effect = Exception(
            "Browser crashed"
        )
        session = _make_mock_session(page)
        with patch("alp.tools.browser_axtree._session", session):
            tool = BrowserAXTreeTool()
            result = tool.execute()
        assert result.success is False
        assert "AX tree extraction error" in result.content
