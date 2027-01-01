"""Browser automation tools — Playwright-based web interaction."""

from __future__ import annotations

import atexit
import base64
import concurrent.futures
import contextlib
import functools
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._paths import resolve_allowed_dirs, write_path_error
from alp.tools._stubs import BaseTool, ToolSpec, _BoundedToolRunner

_NETWORK_SCHEMES = frozenset({"http", "https", "ws", "wss"})


def _ssrf_error(url: object) -> str | None:
    """Return why the browser must not load *url*; local schemes pass."""
    if not isinstance(url, str) or urlsplit(url).scheme.lower() not in (
        _NETWORK_SCHEMES
    ):
        return None
    from alp.security.ssrf import check_ssrf

    return check_ssrf(url)


def _block_private_requests(route: Any) -> None:
    """Abort page and subresource requests that resolve to private hosts."""
    if _ssrf_error(route.request.url):
        route.abort("blockedbyclient")
    else:
        route.continue_()


def _leave_if_private(page: Any) -> str | None:
    """Leave a page that a redirect landed on a private host.

    Playwright routes only the first URL of a redirect chain, so a public
    page can 30x the browser to a metadata or loopback address. Nothing from
    such a page may be handed back to the model.
    """
    error = _ssrf_error(page.url)
    if error:
        page.goto("about:blank")
    return error


# Playwright gives up a wait before the tool's own time limit ends. So a page that
# only loads slowly costs one failed call, not the whole browser.
_PLAYWRIGHT_TIMEOUT_MS = 20_000

_BROWSER_LOCK = threading.Lock()
# ``thread`` is the _BrowserThread that runs the current code.
_CURRENT = threading.local()


def _kill_tree(process: psutil.Process) -> None:
    """Kill *process* and everything it started."""
    try:
        tree = [process, *process.children(recursive=True)]
    except psutil.Error:
        return  # It ended already.
    for member in tree:
        with contextlib.suppress(psutil.Error):
            member.kill()


def _browser_process(browser: Any) -> psutil.Process:
    """The main process of a Chromium browser, which Playwright does not tell."""
    info = browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")
    return psutil.Process(
        next(entry["id"] for entry in info["processInfo"] if entry["type"] == "browser")
    )


class _BrowserThread(_BoundedToolRunner):
    """One thread and the browser that it started.

    Playwright's sync objects work only on the thread that created them, and the
    executor runs each tool call on any of its workers. So everything that
    touches the browser runs here. The thread is a daemon: a page that never
    answers cannot hold up the exit of the process.
    """

    def __init__(self) -> None:
        super().__init__(max_workers=1, max_pending=8, name="alp-browser")
        self._process: psutil.Process | None = None
        self._dropped = False

    def _worker(self) -> None:
        _CURRENT.thread = self
        super()._worker()

    def launched(self, process: psutil.Process) -> None:
        """Remember the browser's process for :meth:`drop`."""
        with _BROWSER_LOCK:
            if self._dropped:
                raise RuntimeError("The browser took too long to start.")
            self._process = process

    def drop(self) -> None:
        """Give up a browser that does not answer. The next call starts a new one.

        Python cannot stop a thread, but the call that hangs fails as soon as
        the browser is gone. Then the thread closes Playwright and ends.
        """
        global _BROWSER_THREAD
        with _BROWSER_LOCK:
            if self._dropped:
                return
            self._dropped = True
            _BROWSER_THREAD = _BrowserThread()
            self.shutdown(last=_session._close)
        if self._process is not None:
            _kill_tree(self._process)


_BROWSER_THREAD = _BrowserThread()
atexit.register(lambda: _BROWSER_THREAD.shutdown())


def on_browser_thread(execute: Callable[..., ToolResult]) -> Callable[..., ToolResult]:
    """Make a tool's ``execute`` run on the browser thread, one call at a time."""

    def work(self: BaseTool, /, **params: Any) -> ToolResult:
        result = execute(self, **params)
        if not result.success:
            _session.wait_for_answer()
        return result

    @functools.wraps(execute)
    def run(self: BaseTool, /, **params: Any) -> ToolResult:
        spec = self.spec
        # A little less than the executor waits, so that the model gets the
        # answer from here, which says what happened to the page.
        limit = spec.timeout_seconds * 0.9
        metadata: dict[str, Any] = {}
        problem = "too many browser actions are waiting. Try again later."
        with _BROWSER_LOCK:
            thread = _BROWSER_THREAD
            future = thread.submit(functools.partial(work, self), **params)
        if future is not None:
            try:
                return future.result(timeout=limit)
            except concurrent.futures.CancelledError:
                problem = (
                    "an earlier action did not finish, so the browser was closed."
                    " Open the page again."
                )
            except concurrent.futures.TimeoutError:
                # A call that still waits for its turn must not run later, when
                # the model was already told that it failed.
                if future.cancel():
                    problem = (
                        "the browser is still busy with an earlier action."
                        " Try again later."
                    )
                else:
                    thread.drop()
                    # The status the executor gives a call it stops waiting for.
                    metadata["status"] = "timeout"
                    problem = (
                        f"no answer after {limit:.0f}s, so the browser was closed."
                        " The action may still have completed. Open the page again."
                    )
        return ToolResult(
            tool_name=spec.name,
            content=f"Browser error: {problem}",
            success=False,
            metadata=metadata,
        )

    return run


class _BrowserSession(threading.local):
    """Manages a shared Playwright browser session (lazy init).

    Every thread sees its own values, so a browser thread that was given up
    never meets the browser of the next one. :meth:`close` may be called
    anywhere.
    """

    def __init__(self) -> None:
        self._playwright = None
        self._browser = None
        self._page = None
        self._crashed = False

    def _ensure_browser(self) -> None:
        if self._page is not None:
            if self._close_if_dead():
                raise RuntimeError("the browser stopped by itself. Open the page again")
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise ImportError(
                "playwright not installed. Install with: uv sync --extra browser"
            )
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(
                headless=True, timeout=_PLAYWRIGHT_TIMEOUT_MS
            )
            thread = getattr(_CURRENT, "thread", None)
            if thread is not None:
                thread.launched(_browser_process(self._browser))
            # Service workers would answer requests without passing the route.
            page = self._browser.new_page(service_workers="block")
            page.set_default_timeout(_PLAYWRIGHT_TIMEOUT_MS)
            page.route("**/*", _block_private_requests)
            page.on("crash", self._note_crash)
        except Exception:
            # A second Playwright cannot start on this thread beside the first.
            self._close()
            raise
        self._page = page

    def _note_crash(self, _page: Any) -> None:
        self._crashed = True

    def _close_if_dead(self) -> bool:
        """Clear up after a browser or page that ended by itself.

        Every later call would fail on it; without it, the next one starts anew.
        """
        connected = self._browser is None or self._browser.is_connected()
        if connected and not self._crashed:
            return False
        with contextlib.suppress(Exception):
            self._close()
        return True

    @property
    def page(self):
        self._ensure_browser()
        return self._page

    def wait_for_answer(self) -> None:
        """Return once the page takes a key event.

        After a failed action, this tells a slow page from one that hangs: here
        a hanging page blocks until the call's time limit drops the browser.
        """
        if self._page is not None:
            with contextlib.suppress(Exception):
                # Releasing a key that is not pressed changes nothing. Unlike
                # evaluate(), it does not wait for a server that is slow.
                self._page.keyboard.up("Shift")
            self._close_if_dead()

    def close(self) -> None:
        """Close the browser. Waits for the action that is running."""
        with _BROWSER_LOCK:
            future = _BROWSER_THREAD.submit(self._close)
        if future is None:
            raise RuntimeError("Too many browser actions are waiting.")
        # Cancelled: the running action hung, and its browser was dropped.
        with contextlib.suppress(concurrent.futures.CancelledError):
            future.result()

    def _close(self) -> None:
        playwright, browser = self._playwright, self._browser
        self._playwright = self._browser = self._page = None
        self._crashed = False
        try:
            if browser:
                browser.close()
        finally:
            if playwright:
                playwright.stop()


_session = _BrowserSession()


# ---------------------------------------------------------------------------
# Tool 1: BrowserNavigateTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("browser_navigate")
class BrowserNavigateTool(BaseTool):
    """Navigate to a URL in the browser."""

    tool_id = "browser_navigate"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_navigate",
            description=(
                "Navigate to a URL in the browser."
                " Returns the page title and text content."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "URL to navigate to.",
                    },
                    "wait_for": {
                        "type": "string",
                        "description": (
                            "Wait condition: 'load', 'domcontentloaded',"
                            " or 'networkidle'. Default: 'load'."
                        ),
                    },
                },
                "required": ["url"],
            },
            category="browser",
            required_capabilities=["network:fetch"],
        )

    @on_browser_thread
    def execute(self, **params: Any) -> ToolResult:
        url = params.get("url", "")
        if not url:
            return ToolResult(
                tool_name="browser_navigate",
                content="No URL provided.",
                success=False,
            )

        wait_for = params.get("wait_for", "load")
        if wait_for not in ("load", "domcontentloaded", "networkidle"):
            wait_for = "load"

        # SSRF check — never skipped. check_ssrf falls back to a pure-Python
        # implementation when the Rust backend is unavailable, so an
        # uncompiled extension must not silently disable SSRF protection.
        from alp.security.ssrf import check_ssrf

        ssrf_error = check_ssrf(url)
        if ssrf_error:
            return ToolResult(
                tool_name="browser_navigate",
                content=f"SSRF blocked: {ssrf_error}",
                success=False,
            )

        try:
            page = _session.page
            response = page.goto(url, wait_until=wait_for)
            landed_error = _leave_if_private(page)
            if landed_error:
                return ToolResult(
                    tool_name="browser_navigate",
                    content=f"SSRF blocked after redirect: {landed_error}",
                    success=False,
                )
            title = page.title()
            text_content = page.inner_text("body")
            if len(text_content) > 5000:
                text_content = text_content[:5000] + "\n\n[Content truncated]"

            status = response.status if response else None
            return ToolResult(
                tool_name="browser_navigate",
                content=f"Title: {title}\n\n{text_content}",
                success=True,
                metadata={"url": url, "title": title, "status": status},
            )
        except ImportError:
            return ToolResult(
                tool_name="browser_navigate",
                content=(
                    "playwright not installed. Install with: uv sync --extra browser"
                ),
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="browser_navigate",
                content=f"Navigation error: {exc}",
                success=False,
            )


# ---------------------------------------------------------------------------
# Tool 2: BrowserClickTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("browser_click")
class BrowserClickTool(BaseTool):
    """Click an element on the page."""

    tool_id = "browser_click"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_click",
            description=(
                "Click an element on the current page. Pass the text you see"
                " on the element (button label, link title), a CSS selector,"
                " or a short description like 'first video result'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "selector": {
                        "type": "string",
                        "description": (
                            "Visible text of the element, a CSS selector, or"
                            " a short description (e.g. 'first video result')."
                        ),
                    },
                    "by_text": {
                        "type": "boolean",
                        "description": (
                            "If true, click by text content"
                            " instead of CSS selector. Default: false."
                        ),
                    },
                    "target": {
                        "type": "string",
                        "description": "Alias for selector.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Alias for selector, for visible element text.",
                    },
                    "element": {
                        "type": "string",
                        "description": "Alias for selector.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Alias for selector.",
                    },
                },
                # Require one accepted spelling without forcing callers to
                # use ``selector`` when an advertised alias is supplied.
                "anyOf": [
                    {"required": ["selector"]},
                    {"required": ["target"]},
                    {"required": ["text"]},
                    {"required": ["element"]},
                    {"required": ["query"]},
                ],
            },
            category="browser",
        )

    _ORDINALS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "last": -1}

    # Filler words stripped from natural-language descriptions before
    # keyword matching ("the first video result" -> "video"). Derive the
    # ordinal entries from the supported mapping so adding one cannot leave it
    # behind as a literal role-name keyword.
    _DESC_STOPWORDS = frozenset(
        "the a an top main big red blue green"
        " result results item element link button option entry row".split()
    ) | frozenset(_ORDINALS)

    @on_browser_thread
    def execute(self, **params: Any) -> ToolResult:
        # Models routinely name this param `target`, `text`, `element` or
        # `query` instead of `selector`; rejecting those costs the whole
        # workflow, so accept the common aliases.
        selector = str(
            params.get("selector")
            or params.get("target")
            or params.get("text")
            or params.get("element")
            or params.get("query")
            or ""
        ).strip()
        if not selector:
            return ToolResult(
                tool_name="browser_click",
                content=(
                    "No selector provided. Pass the visible text of the"
                    " element or a CSS selector."
                ),
                success=False,
            )

        by_text = params.get("by_text", False)

        try:
            page = _session.page
            strategy = self._resolve_and_click(page, selector, by_text)
            return ToolResult(
                tool_name="browser_click",
                content=f"Clicked element: {selector}",
                success=True,
                metadata={
                    "selector": selector,
                    "by_text": by_text,
                    "strategy": strategy,
                },
            )
        except ImportError:
            return ToolResult(
                tool_name="browser_click",
                content=(
                    "playwright not installed. Install with: uv sync --extra browser"
                ),
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="browser_click",
                content=f"Click error: {exc}",
                success=False,
            )

    def _resolve_and_click(self, page: Any, selector: str, by_text: bool) -> str:
        """Resolve *selector* through a strategy ladder and click it.

        LLMs pass anything from precise CSS to plain descriptions like
        "first video result". Strategies from most to least precise: CSS,
        exact text, fuzzy text, YouTube results video title, role-based
        keyword match. Existence is checked with ``count()`` (instant, no
        actionability wait) so bad strategies cost milliseconds; only a
        strategy that actually matched gets a real click timeout. Searches
        the main frame first, then child iframes (consent dialogs and ad
        overlays live there). Returns the name of the winning strategy;
        raises with a list of visible clickable elements when nothing
        matched, so the model can retry sensibly.
        """
        import re

        words = [w for w in re.split(r"\W+", selector.lower()) if w]
        ordinal = next((self._ORDINALS[w] for w in words if w in self._ORDINALS), None)

        def candidates(frame: Any) -> list:
            cands = []
            if not by_text:
                cands.append(("css", frame.locator(selector)))
            cands.append(("text-exact", frame.get_by_text(selector, exact=True)))
            cands.append(
                ("text-fuzzy", frame.get_by_text(re.compile(re.escape(selector), re.I)))
            )
            # YouTube search results: "first video result" must click a
            # video title, not the "Videos" filter chip — so this outranks
            # the generic role-based keyword match below.
            try:
                url = frame.url or ""
            except Exception:
                url = ""
            if "youtube." in url and ("video" in words or "result" in words):
                cands.append(("youtube-result", frame.locator("a#video-title")))
            keywords = [w for w in words if w not in self._DESC_STOPWORDS]
            if keywords:
                pat = re.compile(".*".join(re.escape(k) for k in keywords), re.I)
                for role in ("link", "button"):
                    cands.append((f"role-{role}", frame.get_by_role(role, name=pat)))
            return cands

        def actionable_matches(locator: Any) -> list[Any]:
            """Return click-ordered matches, excluding hidden or disabled ones."""
            count = locator.count()
            matches = []
            # A locator can match hidden mobile/desktop duplicates before the
            # visible control.  Build the actionable sequence first so an
            # ordinal such as "first" means the first element a user can
            # actually click, not the first raw DOM match.
            for index in range(count):
                match = locator.nth(index)
                try:
                    if not match.is_visible() or not match.is_enabled():
                        continue
                except Exception:
                    # The click remains the final Playwright actionability
                    # check, including stability and event-receivability.
                    pass
                matches.append(match)

            if ordinal is not None:
                index = len(matches) - 1 if ordinal == -1 else ordinal
                return [matches[index]] if 0 <= index < len(matches) else []
            return matches

        last_error: Exception | None = None
        for index, frame in enumerate(page.frames):
            for strategy, locator in candidates(frame):
                try:
                    matches = actionable_matches(locator)
                    if not matches:
                        continue
                except Exception:
                    continue  # e.g. selector isn't valid CSS — next rung
                for match in matches:
                    try:
                        match.click(timeout=8000 if index == 0 else 4000)
                        return strategy
                    except Exception as exc:
                        last_error = exc
                        continue

        hint = ""
        try:
            texts = page.evaluate(
                """(limit) => Array.from(
                    document.querySelectorAll('a, button, [role=button], [role=link]')
                ).map(e => (e.innerText || e.getAttribute('aria-label') || '').trim())
                 .filter(t => t && t.length < 80)
                 .filter((t, i, arr) => arr.indexOf(t) === i)
                 .slice(0, limit)""",
                15,
            )
            if texts:
                hint = " Visible clickable elements: " + "; ".join(texts)
        except Exception:
            pass
        detail = f" Last error: {last_error}" if last_error else ""
        raise RuntimeError(
            f"No element matched '{selector}' in the main page or its"
            f" {len(page.frames) - 1} iframe(s).{hint}{detail}"
        )


# ---------------------------------------------------------------------------
# Tool 3: BrowserTypeTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("browser_type")
class BrowserTypeTool(BaseTool):
    """Type text into a form field."""

    tool_id = "browser_type"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_type",
            description=(
                "Type text into a form field on the current page."
                " Can clear the field first or append to existing content."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "selector": {
                        "type": "string",
                        "description": "CSS selector of the input field.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Text to type into the field.",
                    },
                    "clear": {
                        "type": "boolean",
                        "description": (
                            "If true, clear the field before typing. Default: true."
                        ),
                    },
                },
                "required": ["selector", "text"],
            },
            category="browser",
        )

    @on_browser_thread
    def execute(self, **params: Any) -> ToolResult:
        selector = params.get("selector", "")
        text = params.get("text", "")

        if not selector:
            return ToolResult(
                tool_name="browser_type",
                content="No selector provided.",
                success=False,
            )
        if not text:
            return ToolResult(
                tool_name="browser_type",
                content="No text provided.",
                success=False,
            )

        clear = params.get("clear", True)

        try:
            page = _session.page
            if clear:
                page.fill(selector, text)
            else:
                page.type(selector, text)

            return ToolResult(
                tool_name="browser_type",
                content=f"Typed text into: {selector}",
                success=True,
                metadata={"selector": selector},
            )
        except ImportError:
            return ToolResult(
                tool_name="browser_type",
                content=(
                    "playwright not installed. Install with: uv sync --extra browser"
                ),
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="browser_type",
                content=f"Type error: {exc}",
                success=False,
            )


# ---------------------------------------------------------------------------
# Tool 4: BrowserScreenshotTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("browser_screenshot")
class BrowserScreenshotTool(BaseTool):
    """Take a screenshot of the current page."""

    tool_id = "browser_screenshot"
    is_local = False

    def __init__(self, allowed_dirs: list[str] | None = None) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_screenshot",
            description=(
                "Take a screenshot of the current browser page."
                " Returns the screenshot as base64-encoded data."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional file path to save the screenshot.",
                    },
                    "full_page": {
                        "type": "boolean",
                        "description": (
                            "If true, capture the full scrollable page. Default: false."
                        ),
                    },
                },
            },
            category="browser",
        )

    @on_browser_thread
    def execute(self, **params: Any) -> ToolResult:
        path = params.get("path")
        full_page = params.get("full_page", False)

        try:
            save_path = None
            if path:
                save_path = Path(path).expanduser()
                if not save_path.is_absolute() and self._allowed_dirs:
                    save_path = self._allowed_dirs[0] / save_path

                denied = write_path_error(save_path, path, self._allowed_dirs)
                if denied:
                    return ToolResult(
                        tool_name="browser_screenshot", content=denied, success=False
                    )
                save_path = save_path.resolve()

            page = _session.page
            landed_error = _leave_if_private(page)
            if landed_error:
                return ToolResult(
                    tool_name="browser_screenshot",
                    content=f"SSRF blocked: {landed_error}",
                    success=False,
                )
            screenshot_bytes = page.screenshot(full_page=full_page)
            if save_path is not None:
                save_path.parent.mkdir(parents=True, exist_ok=True)
                with save_path.open("wb") as f:
                    f.write(screenshot_bytes)

            b64_data = base64.b64encode(screenshot_bytes).decode("utf-8")

            description = "Screenshot taken"
            if full_page:
                description += " (full page)"
            if path:
                description += f", saved to {path}"

            return ToolResult(
                tool_name="browser_screenshot",
                content=description,
                success=True,
                metadata={"screenshot_base64": b64_data},
            )
        except ImportError:
            return ToolResult(
                tool_name="browser_screenshot",
                content=(
                    "playwright not installed. Install with: uv sync --extra browser"
                ),
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="browser_screenshot",
                content=f"Screenshot error: {exc}",
                success=False,
            )


# ---------------------------------------------------------------------------
# Tool 5: BrowserExtractTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("browser_extract")
class BrowserExtractTool(BaseTool):
    """Extract content from the current page."""

    tool_id = "browser_extract"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_extract",
            description=(
                "Extract content from the current browser page."
                " Supports extracting text, links, or tables."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "selector": {
                        "type": "string",
                        "description": (
                            "CSS selector to extract from. Default: 'body'."
                        ),
                    },
                    "extract_type": {
                        "type": "string",
                        "description": (
                            "Type of extraction: 'text', 'links',"
                            " or 'tables'. Default: 'text'."
                        ),
                    },
                },
            },
            category="browser",
        )

    @on_browser_thread
    def execute(self, **params: Any) -> ToolResult:
        selector = params.get("selector", "body")
        extract_type = params.get("extract_type", "text")

        if extract_type not in ("text", "links", "tables"):
            return ToolResult(
                tool_name="browser_extract",
                content=(
                    f"Invalid extract_type: '{extract_type}'."
                    " Must be 'text', 'links', or 'tables'."
                ),
                success=False,
            )

        try:
            page = _session.page
            landed_error = _leave_if_private(page)
            if landed_error:
                return ToolResult(
                    tool_name="browser_extract",
                    content=f"SSRF blocked: {landed_error}",
                    success=False,
                )

            if extract_type == "text":
                content = page.inner_text(selector)
                if len(content) > 10000:
                    content = content[:10000] + "\n\n[Content truncated]"
                return ToolResult(
                    tool_name="browser_extract",
                    content=content,
                    success=True,
                    metadata={"selector": selector, "extract_type": extract_type},
                )

            elif extract_type == "links":
                links = page.eval_on_selector_all(
                    f"{selector} a[href]",
                    """elements => elements.map(el => ({
                        href: el.href,
                        text: el.innerText.trim()
                    }))""",
                )
                lines = []
                for link in links:
                    text = link.get("text", "")
                    href = link.get("href", "")
                    lines.append(f"- [{text}]({href})")
                content = "\n".join(lines) if lines else "No links found."
                if len(content) > 10000:
                    content = content[:10000] + "\n\n[Content truncated]"
                return ToolResult(
                    tool_name="browser_extract",
                    content=content,
                    success=True,
                    metadata={
                        "selector": selector,
                        "extract_type": extract_type,
                        "num_links": len(links),
                    },
                )

            else:  # tables
                tables_text = page.eval_on_selector_all(
                    f"{selector} table",
                    """elements => elements.map(el => el.innerText)""",
                )
                if tables_text:
                    content = "\n\n---\n\n".join(tables_text)
                else:
                    content = "No tables found."
                if len(content) > 10000:
                    content = content[:10000] + "\n\n[Content truncated]"
                return ToolResult(
                    tool_name="browser_extract",
                    content=content,
                    success=True,
                    metadata={
                        "selector": selector,
                        "extract_type": extract_type,
                        "num_tables": len(tables_text),
                    },
                )

        except ImportError:
            return ToolResult(
                tool_name="browser_extract",
                content=(
                    "playwright not installed. Install with: uv sync --extra browser"
                ),
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="browser_extract",
                content=f"Extract error: {exc}",
                success=False,
            )


__all__ = [
    "BrowserNavigateTool",
    "BrowserClickTool",
    "BrowserTypeTool",
    "BrowserScreenshotTool",
    "BrowserExtractTool",
]
