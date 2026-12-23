"""HTTP request tool — make HTTP requests with SSRF protection."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.security.ssrf import (
    ResponseTooLargeError,
    SSRFBlockedError,
    check_ssrf,
    guarded_client,
    httpx_url,
    read_capped,
)
from alp.tools._stubs import BaseTool, ToolSpec

# Largest response body the tool reads: 1 MB. A larger body is an error.
_MAX_RESPONSE_BYTES = 1_048_576

_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"})

# Default and largest value of the ``timeout`` parameter (seconds)
_DEFAULT_TIMEOUT = 30
_MAX_TIMEOUT = 300

# Cap redirect chains so a malicious server cannot loop us indefinitely.
_MAX_REDIRECTS = 5

# Credentials meant for one origin. A redirect to another origin drops them,
# as httpx and browsers do, so a server cannot bounce them to a third party.
_ORIGIN_BOUND_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return (url.scheme, url.host, url.port)


class _SSRFRedirectError(Exception):
    """Raised when a redirect target fails the SSRF check."""


class _DeadlineStream(httpx.SyncByteStream):
    """A response body that must arrive before the request's deadline.

    httpx limits each read, so a server that sends a byte now and then could
    otherwise hold the request open for as long as it likes.
    """

    def __init__(self, stream: httpx.SyncByteStream, deadline: float) -> None:
        self._stream = stream
        self._deadline = deadline

    def __iter__(self) -> Iterator[bytes]:
        for chunk in self._stream:
            if time.monotonic() > self._deadline:
                raise httpx.ReadTimeout("the response was still arriving")
            yield chunk

    def close(self) -> None:
        self._stream.close()


def _response_text(method: str, response: httpx.Response, body: bytes) -> str:
    """What the model reads: the status line, a blank line and the body."""
    status = response.status_code
    lines = [f"HTTP {status} {httpx.codes.get_reason_phrase(status)}".rstrip()]
    if method == "HEAD":
        # The headers are the whole answer.
        lines += [f"{name}: {value}" for name, value in response.headers.items()]
        return "\n".join(lines)
    text = body.decode(response.encoding or "utf-8", "replace")
    return "\n".join([*lines, "", text or "(empty body)"])


def _header_value(value: Any) -> str:
    """A header value as text; a JSON number or boolean is sent as written."""
    return value if isinstance(value, str) else json.dumps(value)


@ToolRegistry.register("http_request")
class HttpRequestTool(BaseTool):
    """Make HTTP requests to external APIs with SSRF protection."""

    tool_id = "http_request"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="http_request",
            description=(
                "Make an HTTP request to a URL."
                " Supports GET, POST, PUT, DELETE, PATCH,"
                " and HEAD methods. Includes SSRF protection"
                " against private IPs and cloud metadata."
                " The result starts with the HTTP status line; the body"
                " (for HEAD, the headers) follows."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The URL to send the request to.",
                    },
                    "method": {
                        "type": "string",
                        "description": (
                            "HTTP method (GET, POST, PUT, DELETE, PATCH, HEAD)."
                            " Defaults to GET."
                        ),
                    },
                    "headers": {
                        "type": "object",
                        "description": "Optional HTTP headers as key-value pairs.",
                    },
                    "body": {
                        "type": "string",
                        "description": "Optional request body (for POST, PUT, PATCH).",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": (
                            "Timeout in seconds for the whole request"
                            " (default 30, max 300)."
                        ),
                    },
                },
                "required": ["url"],
            },
            category="network",
            # Longer than any request may take, so that this tool's own timeout
            # comes first and closes the connection.
            timeout_seconds=_MAX_TIMEOUT + 10.0,
            required_capabilities=["network:fetch"],
        )

    def execute(self, **params: Any) -> ToolResult:
        url = params.get("url", "")
        if not url:
            return ToolResult(
                tool_name="http_request",
                content="No URL provided.",
                success=False,
            )

        method = params.get("method", "GET").upper()
        if method not in _ALLOWED_METHODS:
            return ToolResult(
                tool_name="http_request",
                content=(
                    f"Unsupported HTTP method: {method}."
                    f" Allowed: {', '.join(sorted(_ALLOWED_METHODS))}."
                ),
                success=False,
            )

        # The guard checks the URL exactly as httpx will send it, and the
        # request below sends that same string: another parser could read a
        # different host out of the model's text (``a\\@127.0.0.1``).
        try:
            url = httpx_url(url)
        except ValueError as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"SSRF protection blocked request: {exc}",
                success=False,
            )
        ssrf_error = check_ssrf(url)
        if ssrf_error:
            return ToolResult(
                tool_name="http_request",
                content=f"SSRF protection blocked request: {ssrf_error}",
                success=False,
            )

        # Header values are sent verbatim. They come from the model, so they
        # must never be expanded against the host environment, which holds
        # the provider API keys.
        headers = {
            str(name): _header_value(value)
            for name, value in (params.get("headers") or {}).items()
        }
        body = params.get("body")
        try:
            timeout = float(params.get("timeout", _DEFAULT_TIMEOUT))
        except (TypeError, ValueError):
            timeout = _DEFAULT_TIMEOUT
        timeout = max(1, min(timeout, _MAX_TIMEOUT))

        # No Rust fast path: the request is checked and sent as httpx reads
        # it, and the Rust tool returns no headers or status metadata.
        try:
            t0 = time.time()
            deadline = time.monotonic() + timeout
            # The guarded client connects only to addresses it checked itself
            # and ignores proxy variables; see ``alp.security.ssrf``.
            with guarded_client(timeout=timeout) as client:
                # Follow redirects manually so each hop is re-checked for SSRF:
                # an allowed public URL must not be able to 30x-redirect us to
                # an internal/metadata address.
                response = self._request_following_redirects(
                    client,
                    method,
                    url,
                    headers=headers,
                    content=body,
                    deadline=deadline,
                )
                response.stream = _DeadlineStream(response.stream, deadline)
                try:
                    raw_body = read_capped(response, _MAX_RESPONSE_BYTES)
                except ResponseTooLargeError as exc:
                    return ToolResult(
                        tool_name="http_request",
                        content=str(exc),
                        success=False,
                        metadata={
                            "status_code": response.status_code,
                            "headers": dict(response.headers),
                            "content_type": response.headers.get("content-type", ""),
                            "max_bytes": _MAX_RESPONSE_BYTES,
                        },
                    )
                finally:
                    response.close()
            elapsed_ms = (time.time() - t0) * 1000

            # An error status is still an answer: a failed result would skip
            # the scan of untrusted content for injected instructions.
            return ToolResult(
                tool_name="http_request",
                content=_response_text(method, response, raw_body),
                success=True,
                metadata={
                    "status_code": response.status_code,
                    "headers": dict(response.headers),
                    "content_type": response.headers.get("content-type", ""),
                    "elapsed_ms": round(elapsed_ms, 2),
                },
            )
        except SSRFBlockedError as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"SSRF protection blocked request: {exc}",
                success=False,
            )
        except httpx.TimeoutException as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"Request timed out after {timeout:g}s: {exc}",
                success=False,
            )
        except _SSRFRedirectError as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"SSRF protection blocked redirect: {exc}",
                success=False,
            )
        except httpx.RequestError as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"Request error: {exc}",
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"Unexpected error: {exc}",
                success=False,
            )

    @staticmethod
    def _request_following_redirects(
        client: httpx.Client,
        method: str,
        url: str,
        *,
        headers: dict,
        content: Any,
        deadline: float,
    ) -> httpx.Response:
        """Issue the request, re-checking SSRF on every redirect hop.

        httpx's built-in ``follow_redirects`` would chase a 30x ``Location``
        without re-validating it, letting a public URL bounce us to an internal
        host. We follow manually and run :func:`check_ssrf` on each target.
        The returned response is streamed: its body is not read yet.
        """
        current_url = url
        current_method = method
        body = content
        for _ in range(_MAX_REDIRECTS + 1):
            request = client.build_request(
                current_method,
                current_url,
                headers=headers,
                content=body,
                timeout=max(0.001, deadline - time.monotonic()),
            )
            response = client.send(request, stream=True)
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            location = response.headers.get("location", "")
            if not location:
                return response
            # A redirect's body is never read.
            response.close()
            # Resolve relative redirects with httpx itself, then check and
            # fetch that exact string.
            try:
                current_url = httpx_url(response.url.join(location))
            except ValueError as exc:
                raise _SSRFRedirectError(str(exc)) from None
            ssrf_error = check_ssrf(current_url)
            if ssrf_error:
                raise _SSRFRedirectError(ssrf_error)
            if _origin(httpx.URL(current_url)) != _origin(response.url):
                headers = {
                    k: v
                    for k, v in headers.items()
                    if k.lower() not in _ORIGIN_BOUND_HEADERS
                }
            # Per RFC 7231, 301/302/303 turn the method into GET and drop
            # the body (except for HEAD).
            if response.status_code in (301, 302, 303) and current_method != "HEAD":
                current_method = "GET"
                body = None
        raise _SSRFRedirectError(f"Exceeded maximum of {_MAX_REDIRECTS} redirects.")


__all__ = ["HttpRequestTool"]
