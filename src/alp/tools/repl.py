"""Persistent Python REPL tool — maintains state across calls within a session.

Unlike ``CodeInterpreterTool`` (which runs each snippet in a fresh subprocess),
this tool keeps variables, functions, and imports alive across invocations
within the same session.
"""

from __future__ import annotations

import io
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.code_interpreter import (
    UnsafeCodeError,
    _validate_ast,
    allowed_code_rules,
)

# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

# Layer 1: Pattern blocklist
_BLOCKED_PATTERNS = [
    "os.system",
    "os.popen",
    "subprocess",
    "shutil.rmtree",
    "__import__",
    "open(",
    "ctypes",
    "socket",
    "http.client",
    "urllib",
]

# Layer 2: Restricted builtins — remove dangerous ones. The code runs in the
# ALP process, so reflection builtins are removed as well as blocked by name.
_REMOVED_BUILTINS = {
    "open",
    "exec",
    "eval",
    "compile",
    "__import__",
    "breakpoint",
    "exit",
    "quit",
    "input",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "memoryview",
    "help",
}

# Layer 3: Safe import allowlist. Modules that read attributes or evaluate
# code from strings at run time are left out: ``operator.attrgetter``,
# ``string.Formatter.get_field``, ``functools.update_wrapper``,
# ``typing.get_type_hints``, ``enum.global_enum`` and ``dataclasses`` would
# each walk past the AST checks into the host process.
_SAFE_IMPORT_MODULES = frozenset(
    {
        "math",
        "cmath",
        "decimal",
        "fractions",
        "random",
        "statistics",
        "itertools",
        "collections",
        "re",
        "textwrap",
        "datetime",
        "time",
        "calendar",
        "json",
        "csv",
        "copy",
        "heapq",
        "bisect",
        "array",
        "pprint",
        "abc",
        "numbers",
    }
)


def _make_safe_import(allowed: frozenset = _SAFE_IMPORT_MODULES):
    """Return a custom __import__ that only allows safe modules."""
    if isinstance(__builtins__, dict):
        real_import = __builtins__["__import__"]
    else:
        real_import = __builtins__.__import__  # type: ignore[union-attr]

    def _safe_import(name: str, *args: Any, **kwargs: Any) -> Any:
        top_level = name.split(".")[0]
        if top_level not in allowed:
            raise ImportError(
                f"Import of '{name}' is not allowed. "
                f"Allowed modules: {', '.join(sorted(allowed))}"
            )
        return real_import(name, *args, **kwargs)

    return _safe_import


def _make_restricted_builtins() -> dict[str, Any]:
    """Build a builtins dict with dangerous functions removed."""
    import builtins

    safe = {k: v for k, v in vars(builtins).items() if k not in _REMOVED_BUILTINS}
    safe["__import__"] = _make_safe_import()
    return safe


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------


@dataclass
class _ReplSession:
    session_id: str
    namespace: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    last_used: float = field(default_factory=time.time)
    execution_count: int = 0


class _ReplTimedOut(BaseException):
    """Cooperative deadline reached while executing a REPL-owned frame."""


# ---------------------------------------------------------------------------
# Output capture
# ---------------------------------------------------------------------------

# The buffers of the REPL call that runs on the current thread.
_CAPTURED = threading.local()
_capture_lock = threading.Lock()
_captures = 0


class _PerThreadStream:
    """Stands in for ``sys.stdout`` or ``sys.stderr`` while REPL code runs.

    Those two belong to the whole process. What a REPL thread writes goes to
    its own buffer; every other thread still writes to the original stream.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self.original = getattr(sys, name)

    def __getattr__(self, attribute: str) -> Any:
        target = getattr(_CAPTURED, self._name, self.original)
        # A process without a console has no stream: drop the text.
        return getattr(io.StringIO() if target is None else target, attribute)


@contextmanager
def _capture_thread_output(stdout: io.StringIO, stderr: io.StringIO) -> Iterator[None]:
    """Collect what the current thread writes to stdout and stderr.

    Safe for overlapping calls: the first one replaces the process streams and
    the last one, in whatever order they end, puts them back.
    """
    global _captures
    _CAPTURED.stdout, _CAPTURED.stderr = stdout, stderr
    with _capture_lock:
        _captures += 1
        if _captures == 1:
            sys.stdout = _PerThreadStream("stdout")
            sys.stderr = _PerThreadStream("stderr")
    try:
        yield
    finally:
        with _capture_lock:
            _captures -= 1
            if _captures == 0:
                # Leave a stream that other code put there in the meantime.
                if isinstance(sys.stdout, _PerThreadStream):
                    sys.stdout = sys.stdout.original
                if isinstance(sys.stderr, _PerThreadStream):
                    sys.stderr = sys.stderr.original
        del _CAPTURED.stdout, _CAPTURED.stderr


# ---------------------------------------------------------------------------
# REPL Tool
# ---------------------------------------------------------------------------


@ToolRegistry.register("repl")
class ReplTool(BaseTool):
    """Persistent Python REPL with session management.

    Parameters
    ----------
    timeout:
        Maximum execution time in seconds per call.
    max_output:
        Maximum characters of captured output.
    max_sessions:
        Maximum concurrent sessions (LRU eviction).
    """

    tool_id = "repl"

    def __init__(
        self,
        timeout: int = 30,
        max_output: int = 10000,
        max_sessions: int = 16,
    ) -> None:
        self._timeout = timeout
        self._max_output = max_output
        self._max_sessions = max_sessions
        self._sessions: dict[str, _ReplSession] = {}
        self._lock = threading.Lock()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="repl",
            description=(
                "Execute Python code in a persistent REPL session. "
                "Variables, functions, and imports persist across calls "
                "within the same session. "
                f"{allowed_code_rules(_SAFE_IMPORT_MODULES)}"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python code to execute.",
                    },
                    "session_id": {
                        "type": "string",
                        "description": (
                            "Session ID for state persistence. "
                            "Omit to auto-create a new session."
                        ),
                    },
                    "reset": {
                        "type": "boolean",
                        "description": "Reset the session state before execution.",
                    },
                },
                "required": ["code"],
            },
            category="code",
            # Longer than the code may run, so that this tool's own timeout, which
            # stops the code and keeps its output, comes first.
            timeout_seconds=self._timeout + 5.0,
            metadata={"structured_allow_object_text": True},
        )

    def execute(self, **params: Any) -> ToolResult:
        code = params.get("code", "")
        session_id = params.get("session_id")
        reset = params.get("reset", False)

        if not code or not code.strip():
            return ToolResult(
                tool_name="repl",
                content="No code provided.",
                success=False,
            )

        # Security pattern check
        for pattern in _BLOCKED_PATTERNS:
            if pattern in code:
                return ToolResult(
                    tool_name="repl",
                    content=f"Blocked: code contains prohibited pattern '{pattern}'",
                    success=False,
                )

        # Resolve session
        session = self._resolve_session(session_id, reset)

        # Layer 4: structural validation shared with code_interpreter. The
        # substring check above is trivially bypassed on its own, and this
        # code runs inside the ALP process.
        bound_modules = {
            name: value
            for name, value in session.namespace.items()
            if isinstance(value, ModuleType)
        }
        try:
            _validate_ast(
                code,
                allowed_imports=_SAFE_IMPORT_MODULES,
                bound_modules=bound_modules,
            )
        except UnsafeCodeError as exc:
            return ToolResult(
                tool_name="repl",
                content=f"Blocked by code validation: {exc}",
                success=False,
                metadata={"session_id": session.session_id},
            )
        except SyntaxError as exc:
            return ToolResult(
                tool_name="repl",
                content=f"SyntaxError: {exc}",
                success=False,
                metadata={"session_id": session.session_id},
            )

        # Execute with timeout
        output, error = self._exec_with_timeout(code, session)

        # Update session metadata
        session.last_used = time.time()
        session.execution_count += 1

        # Keep what was printed before an error, and truncate the two apart so
        # that a long output cannot cut the error off.
        content = self._truncate(output)
        if error:
            if content and not content.endswith("\n"):
                content += "\n"
            content += self._truncate(error)

        return ToolResult(
            tool_name="repl",
            content=content or "(no output)",
            success=not error,
            metadata={
                "session_id": session.session_id,
                "execution_count": session.execution_count,
            },
        )

    def _truncate(self, text: str) -> str:
        if len(text) > self._max_output:
            return text[: self._max_output] + "\n... (output truncated)"
        return text

    # ------------------------------------------------------------------
    # Session management
    # ------------------------------------------------------------------

    def _resolve_session(
        self,
        session_id: str | None,
        reset: bool = False,
    ) -> _ReplSession:
        """Get or create a session, with LRU eviction at max_sessions."""
        with self._lock:
            if session_id and session_id in self._sessions and not reset:
                session = self._sessions[session_id]
                return session

            if session_id and session_id in self._sessions and reset:
                # Reset existing session
                session = self._sessions[session_id]
                session.namespace = {"__builtins__": _make_restricted_builtins()}
                session.execution_count = 0
                return session

            # Create new session
            sid = session_id or str(uuid.uuid4())

            # LRU eviction if at capacity
            if len(self._sessions) >= self._max_sessions:
                oldest_id = min(
                    self._sessions,
                    key=lambda k: self._sessions[k].last_used,
                )
                del self._sessions[oldest_id]

            session = _ReplSession(
                session_id=sid,
                namespace={"__builtins__": _make_restricted_builtins()},
            )
            self._sessions[sid] = session
            return session

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def _exec_with_timeout(
        self,
        code: str,
        session: _ReplSession,
    ) -> tuple[str, str]:
        """Execute code with a deadline checked in REPL-owned Python frames.

        External library calls may finish later. Cancellation is checked in
        REPL-compiled frames instead of injecting an exception into arbitrary
        library code.

        Returns (output, error); the error is empty when the code succeeded.
        """
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        errors: list[str] = []
        timed_out = f"Execution timed out after {self._timeout} seconds."
        cancelled = threading.Event()
        deadline = time.perf_counter() + self._timeout

        def _check_deadline(frame, event, arg):
            # Only REPL-compiled code is traced; library frames are left alone.
            if frame.f_code.co_filename != "<repl>":
                return None
            # CPython 3.11 can omit repeated line events for a one-line busy
            # loop. Opcode events keep its deadline observable too. External
            # library frames remain untraced and are never interrupted here.
            frame.f_trace_opcodes = True
            if cancelled.is_set() or time.perf_counter() >= deadline:
                raise _ReplTimedOut
            return _check_deadline

        def _run() -> None:
            previous_trace = sys.gettrace()
            try:
                sys.settrace(_check_deadline)
                with _capture_thread_output(stdout_buf, stderr_buf):
                    # Try eval first for expression display (REPL-like behavior)
                    try:
                        compiled = compile(code, "<repl>", "eval")
                        # Running code is this tool's purpose. Its namespace has
                        # restricted builtins, an import allowlist and a deadline.
                        # nosemgrep: eval-detected
                        val = eval(compiled, session.namespace)  # noqa: S307
                        if val is not None:
                            print(repr(val))  # noqa: T201
                    except SyntaxError:
                        # Not an expression — execute as statements
                        compiled = compile(code, "<repl>", "exec")
                        # nosemgrep: exec-detected -- same restricted namespace as above
                        exec(compiled, session.namespace)  # noqa: S102
            except _ReplTimedOut:
                errors.append(timed_out)
            except BaseException as exc:  # SystemExit is not a success either
                errors.append(f"{type(exc).__name__}: {exc}")
            finally:
                sys.settrace(previous_trace)

        thread = threading.Thread(
            target=_run, daemon=True, name=f"alp-repl-{session.session_id}"
        )
        thread.start()
        thread.join(timeout=self._timeout)

        if thread.is_alive():
            cancelled.set()
            # Ordinary Python loops exit promptly. Blocking native calls may
            # finish later; do not inject exceptions into arbitrary thread code.
            thread.join(timeout=0.1)
            errors[:] = [timed_out]

        output = stdout_buf.getvalue()
        err = stderr_buf.getvalue()
        if err:
            output += ("\n" if output else "") + err
        return output, errors[0] if errors else ""


__all__ = ["ReplTool"]
