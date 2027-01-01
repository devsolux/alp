"""Tests for the persistent REPL tool."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from alp.core.registry import ToolRegistry
from alp.core.types import ToolCall
from alp.tools._stubs import ORIGIN_SYSTEM, ToolExecutor
from alp.tools.repl import ReplTool


class TestReplSpec:
    def test_spec_name(self):
        tool = ReplTool()
        assert tool.spec.name == "repl"

    def test_spec_category(self):
        tool = ReplTool()
        assert tool.spec.category == "code"

    def test_structured_object_text_opt_in(self):
        tool = ReplTool()
        assert tool.spec.metadata["structured_allow_object_text"] is True

    def test_spec_parameters(self):
        tool = ReplTool()
        params = tool.spec.parameters
        assert params["type"] == "object"
        assert "code" in params["properties"]
        assert "session_id" in params["properties"]
        assert "reset" in params["properties"]
        assert params["required"] == ["code"]

    def test_tool_id(self):
        tool = ReplTool()
        assert tool.tool_id == "repl"

    def test_to_openai_function(self):
        tool = ReplTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "repl"


class TestReplBasicExecution:
    def test_expression(self):
        tool = ReplTool()
        result = tool.execute(code="2 + 2")
        assert result.success
        assert "4" in result.content

    def test_print(self):
        tool = ReplTool()
        result = tool.execute(code="print('hello')")
        assert result.success
        assert "hello" in result.content

    def test_multiline(self):
        tool = ReplTool()
        result = tool.execute(code="x = 5\nprint(x * 2)")
        assert result.success
        assert "10" in result.content

    def test_no_output(self):
        tool = ReplTool()
        result = tool.execute(code="x = 42")
        assert result.success
        assert result.content == "(no output)"


class TestReplStatePersistence:
    def test_variable_persists(self):
        tool = ReplTool()
        r1 = tool.execute(code="x = 42")
        sid = r1.metadata["session_id"]
        r2 = tool.execute(code="print(x)", session_id=sid)
        assert r2.success
        assert "42" in r2.content

    def test_function_persists(self):
        tool = ReplTool()
        r1 = tool.execute(code="def square(n): return n * n")
        sid = r1.metadata["session_id"]
        r2 = tool.execute(code="square(7)", session_id=sid)
        assert r2.success
        assert "49" in r2.content

    def test_import_persists(self):
        tool = ReplTool()
        r1 = tool.execute(code="import math")
        sid = r1.metadata["session_id"]
        r2 = tool.execute(code="math.sqrt(16)", session_id=sid)
        assert r2.success
        assert "4.0" in r2.content

    def test_class_persists(self):
        tool = ReplTool()
        r1 = tool.execute(code="class Foo:\n    val = 99")
        sid = r1.metadata["session_id"]
        r2 = tool.execute(code="Foo.val", session_id=sid)
        assert r2.success
        assert "99" in r2.content

    def test_mutable_state_across_calls(self):
        tool = ReplTool()
        r1 = tool.execute(code="data = []")
        sid = r1.metadata["session_id"]
        tool.execute(code="data.append(1)", session_id=sid)
        tool.execute(code="data.append(2)", session_id=sid)
        r4 = tool.execute(code="print(data)", session_id=sid)
        assert "[1, 2]" in r4.content


class TestReplSessionManagement:
    def test_auto_create_session(self):
        tool = ReplTool()
        result = tool.execute(code="x = 1")
        assert "session_id" in result.metadata
        assert result.metadata["session_id"]

    def test_explicit_session_id(self):
        tool = ReplTool()
        result = tool.execute(code="x = 1", session_id="my-session")
        assert result.metadata["session_id"] == "my-session"

    def test_session_isolation(self):
        tool = ReplTool()
        tool.execute(code="x = 'session_a'", session_id="a")
        tool.execute(code="x = 'session_b'", session_id="b")
        r3 = tool.execute(code="print(x)", session_id="a")
        assert "session_a" in r3.content

    def test_session_reset(self):
        tool = ReplTool()
        tool.execute(code="x = 42", session_id="s1")
        tool.execute(code="print('reset')", session_id="s1", reset=True)
        result = tool.execute(code="print(x)", session_id="s1")
        assert not result.success
        assert "NameError" in result.content

    def test_execution_count(self):
        tool = ReplTool()
        r1 = tool.execute(code="x = 1", session_id="cnt")
        assert r1.metadata["execution_count"] == 1
        r2 = tool.execute(code="x += 1", session_id="cnt")
        assert r2.metadata["execution_count"] == 2

    def test_lru_eviction(self):
        tool = ReplTool(max_sessions=2)
        tool.execute(code="x = 'first'", session_id="s1")
        time.sleep(0.01)
        tool.execute(code="x = 'second'", session_id="s2")
        time.sleep(0.01)
        # s1 is oldest; creating s3 should evict s1
        tool.execute(code="x = 'third'", session_id="s3")
        # s1 should be gone — new session with no x
        result = tool.execute(code="print(x)", session_id="s1")
        assert "NameError" in result.content


class TestReplErrorHandling:
    def test_syntax_error(self):
        tool = ReplTool()
        result = tool.execute(code="def foo(")
        assert not result.success
        assert "SyntaxError" in result.content

    def test_runtime_error(self):
        tool = ReplTool()
        result = tool.execute(code="1 / 0")
        assert not result.success
        assert "ZeroDivisionError" in result.content

    def test_name_error(self):
        tool = ReplTool()
        result = tool.execute(code="print(undefined)")
        assert not result.success
        assert "NameError" in result.content

    def test_output_before_an_error_is_kept(self):
        result = ReplTool().execute(code="print('before')\n1 / 0")
        assert not result.success
        assert result.content == "before\nZeroDivisionError: division by zero"

    def test_long_output_does_not_cut_off_the_error(self):
        result = ReplTool(max_output=50).execute(code="print('x' * 200)\n1 / 0")
        assert "output truncated" in result.content
        assert result.content.endswith("ZeroDivisionError: division by zero")

    def test_system_exit_is_an_error(self):
        result = ReplTool().execute(code="print('before')\nraise SystemExit(3)")
        assert not result.success
        assert result.content == "before\nSystemExit: 3"

    def test_error_doesnt_corrupt_session(self):
        tool = ReplTool()
        tool.execute(code="x = 10", session_id="err")
        tool.execute(code="1 / 0", session_id="err")  # Error
        r3 = tool.execute(code="print(x)", session_id="err")
        assert r3.success
        assert "10" in r3.content

    def test_no_code(self):
        tool = ReplTool()
        result = tool.execute(code="")
        assert not result.success
        assert "No code" in result.content


class TestReplSecurity:
    def test_blocked_os_system(self):
        tool = ReplTool()
        result = tool.execute(code="os.system('ls')")
        assert not result.success
        assert "Blocked" in result.content

    def test_blocked_subprocess(self):
        tool = ReplTool()
        result = tool.execute(code="import subprocess")
        assert not result.success
        assert "Blocked" in result.content

    def test_blocked_open(self):
        tool = ReplTool()
        result = tool.execute(code="f = open('file.txt')")
        assert not result.success
        assert "Blocked" in result.content

    def test_safe_imports_allowed(self):
        tool = ReplTool()
        result = tool.execute(code="import math\nprint(math.pi)")
        assert result.success
        assert "3.14" in result.content

    def test_safe_json_import(self):
        tool = ReplTool()
        result = tool.execute(code="import json\nprint(json.dumps({'a': 1}))")
        assert result.success
        assert '"a"' in result.content

    def test_unsafe_import_blocked(self):
        tool = ReplTool()
        result = tool.execute(code="import os")
        assert not result.success
        assert "not allowed" in result.content


class TestReplSandboxEscapes:
    """The REPL runs in the ALP process; none of these may reach ``os``."""

    @pytest.mark.parametrize(
        "code",
        [
            "import typing\ntyping.sys.modules['os'].getpid()",
            "import json\njson.codecs.open('/etc/hosts').read()",
            "import fractions\nfractions.sys",
            "import operator\noperator.attrgetter('real')",
            "import string\nstring.Formatter().get_field('0', [1], {})",
            "import functools\nfunctools.update_wrapper",
            "import enum",
            "import dataclasses",
            "import collections.abc",
            "from collections import abc",
            "import json\nalias = json\nalias.codecs",
            "g = (i for i in [0])\nf = g.gi_frame.f_back",
            "match (i for i in [0]):\n    case object(gi_frame=f):\n        pass",
            "getattr(1, 'real')",
            "().__class__.__base__.__subclasses__()",
            "P = type('P', (), {'__match_args__': ('__globals__',)})\n"
            "match print:\n    case P(g):\n        pass",
            "import json\n'{0.__globals__[codecs]}'.format(json.loads)",
            # Names an allowed module imported but does not export.
            "import calendar\ncalendar.global_enum",
            "from copy import dispatch_table",
            "class A:\n    import json\nA.json.codecs",
            "import json\njson.loads = print",
        ],
    )
    def test_escape_is_blocked_before_running(self, code):
        result = ReplTool().execute(code=code)
        assert not result.success
        assert "Blocked" in result.content or "not allowed" in result.content

    def test_module_imported_earlier_is_still_checked(self):
        tool = ReplTool()
        first = tool.execute(code="import json")
        assert first.success
        sid = first.metadata["session_id"]
        result = tool.execute(code="json.codecs", session_id=sid)
        assert not result.success
        assert "Blocked by code validation" in result.content
        result = tool.execute(code="import time as json", session_id=sid)
        assert not result.success
        assert "already names another module" in result.content
        ok = tool.execute(code="json.dumps([1])", session_id=sid)
        assert ok.success
        assert "[1]" in ok.content

    def test_the_description_names_what_is_allowed(self):
        from alp.tools.repl import _SAFE_IMPORT_MODULES

        description = ReplTool().spec.description
        assert ", ".join(sorted(_SAFE_IMPORT_MODULES)) in description
        assert "f-string" in description

    def test_reflection_builtins_are_absent_at_run_time(self):
        from alp.tools.repl import _make_restricted_builtins

        builtins = _make_restricted_builtins()
        for name in ("getattr", "setattr", "vars", "globals", "open", "eval"):
            assert name not in builtins


class TestReplTimeout:
    def test_sleep_timeout(self):
        tool = ReplTool(timeout=0.05)
        release = threading.Event()
        session = tool._resolve_session(None)
        session.namespace["native_wait"] = release.wait
        try:
            result = tool.execute(code="native_wait()", session_id=session.session_id)
            assert not result.success
            assert "timed out" in result.content
        finally:
            release.set()
            for thread in threading.enumerate():
                if thread.name == f"alp-repl-{session.session_id}":
                    thread.join(timeout=2)

    def test_infinite_loop_timeout(self):
        tool = ReplTool(timeout=1)
        result = tool.execute(code="while True: pass")
        assert not result.success
        assert "timed out" in result.content

    def test_busy_loop_exits_without_stopping_an_unrelated_thread(self):
        done = threading.Event()
        unrelated = threading.Thread(target=done.wait, daemon=True)
        unrelated.start()
        tool = ReplTool(timeout=0.05)

        try:
            result = tool.execute(code="while True: pass")
            assert not result.success
            assert "timed out" in result.content
            name = f"alp-repl-{result.metadata['session_id']}"
            workers = [t for t in threading.enumerate() if t.name == name]
            for worker in workers:
                worker.join(timeout=2)
            assert not any(t.is_alive() for t in workers)
            assert unrelated.is_alive()
        finally:
            done.set()
            unrelated.join(timeout=2)

    def test_ordinary_exception_handler_cannot_swallow_the_deadline(self):
        tool = ReplTool(timeout=0.05)
        code = """\
while True:
    try:
        pass
    except Exception:
        pass
"""
        result = tool.execute(code=code)
        assert not result.success
        assert "timed out" in result.content

    def test_output_before_the_deadline_is_kept(self):
        result = ReplTool(timeout=0.2).execute(code="print('step 1')\nwhile True: pass")
        assert not result.success
        assert result.content == "step 1\nExecution timed out after 0.2 seconds."

    def test_executor_leaves_time_for_the_tool_to_report_its_own_timeout(self):
        tool = ReplTool(timeout=1)
        call = ToolCall(
            id="1", name="repl", arguments='{"code": "print(1)\\nwhile True: pass"}'
        )
        result = ToolExecutor([tool]).execute(call, origin=ORIGIN_SYSTEM)
        assert result.content == "1\nExecution timed out after 1 seconds."
        assert ReplTool().spec.timeout_seconds > 30


class TestReplOverlappingCalls:
    """``sys.stdout`` belongs to the process, not to one call (regression)."""

    @staticmethod
    def _start(tool, code, barriers):
        """Run *code*, which can call ``wait(name)``, on its own thread."""
        session = tool._resolve_session(None)
        session.namespace["wait"] = lambda name: barriers[name].wait(timeout=20)
        results = []
        thread = threading.Thread(
            target=lambda: results.append(
                tool.execute(code=code, session_id=session.session_id)
            )
        )
        thread.start()
        return thread, results

    def test_each_call_gets_its_own_output(self, capsys):
        before = sys.stdout, sys.stderr
        tool = ReplTool(timeout=30)
        barriers = {name: threading.Barrier(2) for name in ("start", "end")}
        # "a" starts first and ends first, while "b" is still running.
        first, a = self._start(
            tool, "print('a1')\nwait('start')\nprint('a2')", barriers
        )
        second, b = self._start(
            tool, "wait('start')\nprint('b1')\nwait('end')\nprint('b2')", barriers
        )
        first.join()
        print("from the server")
        barriers["end"].wait(timeout=20)
        second.join()

        assert a[0].content == "a1\na2\n"
        assert b[0].content == "b1\nb2\n"
        assert (sys.stdout, sys.stderr) == before
        assert capsys.readouterr().out == "from the server\n"

    def test_native_call_past_its_deadline_does_not_keep_the_output(self, capsys):
        before = sys.stdout, sys.stderr
        tool = ReplTool(timeout=0.2)
        barriers = {"end": threading.Barrier(2)}
        thread, stuck = self._start(tool, "print('x')\nwait('end')", barriers)
        thread.join()
        assert stuck[0].content == "x\nExecution timed out after 0.2 seconds."

        print("from the server")
        assert capsys.readouterr().out == "from the server\n"
        assert tool.execute(code="print('next')").content == "next\n"

        worker = next(
            t
            for t in threading.enumerate()
            if t.name == f"alp-repl-{stuck[0].metadata['session_id']}"
        )
        barriers["end"].wait(timeout=20)
        worker.join(timeout=20)
        assert (sys.stdout, sys.stderr) == before


class TestReplOutput:
    def test_truncation(self):
        tool = ReplTool(max_output=50)
        result = tool.execute(code="print('x' * 200)")
        assert "truncated" in result.content

    def test_expression_display(self):
        """Expressions should show their repr (REPL-like behavior)."""
        tool = ReplTool()
        result = tool.execute(code="2 + 2")
        assert "4" in result.content

    def test_string_expression_display(self):
        tool = ReplTool()
        result = tool.execute(code="'hello'")
        assert "hello" in result.content


class TestReplRegistration:
    def test_registered(self):
        # Re-register after conftest clears all registries
        ToolRegistry.register_value("repl", ReplTool)
        assert ToolRegistry.contains("repl")
