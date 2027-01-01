"""code_interpreter: AST validation blocks substring-filter bypasses."""

from __future__ import annotations

import platform

import pytest

from alp.tools.code_interpreter import _validate_ast


class TestCodeInterpreterValidation:
    @pytest.mark.parametrize(
        "code",
        [
            "import os",
            "import subprocess as s",
            "from os import system",
            "import io",
            "from io import open as reader",
            "import platform",
            "getattr(__builtins__, 'system')",
            "eval ('1+1')",  # a space defeats a substring check
            "().__class__.__base__.__subclasses__()",
            "open('/etc/passwd')",
            "__import__('os')",
            # Public module re-exports reach open() and os.
            "import json\njson.codecs.open('/etc/passwd')",
            "import json\njson.decoder.re.enum.sys.modules['posix']",
            "import json as j\nj.codecs",
            "from json import codecs",
            "from json import decoder",
            "from json import _default_decoder",
            "import json\nm = json\nm.codecs",
            "import json\nprint([json][0].codecs)",
            # Frame introspection reaches the real builtins.
            "(i for i in [0]).gi_frame.f_builtins['__import__']('os')",
            "def g():\n    yield 1\nx = g()\nx.gi_frame",
            "match (i for i in [0]):\n    case object(gi_frame=f):\n        pass",
            "match 1:\n    case object(__class__=c):\n        pass",
            # Positional class patterns read the names in ``__match_args__``.
            "P = type('P', (), {'__match_args__': ('__globals__',)})\n"
            "match print:\n    case P(g):\n        pass",
            "match 1:\n    case int(x):\n        pass",
            # Format fields read attributes by name.
            "'{0.__globals__}'.format(print)",
            "'{a.__globals__}'.format_map({'a': print})",
            "f = str.format",
            "match '{0.__globals__}':\n    case str(format=f):\n        pass",
            # Ways to hold a module as an ordinary object.
            "import json\ntry:\n    json.nope\nexcept AttributeError as e:\n"
            "    e.obj.codecs",
            "try:\n    f()\nexcept AttributeError as e:\n    e.obj.codecs",
            "class A:\n    import json\nA.json.codecs",
            "class A:\n    if True:\n        import json as j\nA.j.codecs",
            "import json as m\nimport time as m\nm.codecs",
            # A rebound ``__builtins__`` brings its own ``__import__``.
            "match {}:\n    case __builtins__:\n        pass",
            "match {}:\n    case {**__builtins__}:\n        pass",
            "match []:\n    case [*__builtins__]:\n        pass",
            "import json as __builtins__",
            "try:\n    f()\nexcept ValueError as __builtins__:\n    pass",
            # The REPL shares its modules with the ALP process.
            "import json\njson.loads = print",
            "import json\ndel json.loads",
        ],
    )
    def test_dangerous_code_blocked(self, code):
        # The tools package is reloaded in parts of the full suite to restore
        # registry decorators, so catch the stable public base rather than a
        # pre-reload UnsafeCodeError class object.
        with pytest.raises((ValueError, SyntaxError)):
            _validate_ast(code)

    @pytest.mark.parametrize(
        "code",
        [
            "print(sum(range(10)))",
            "import math\nprint(math.sqrt(2))",
            "import json\nprint(json.dumps({'a': 1}))",
            "xs = [i * 2 for i in range(5)]\nprint(xs)",
            "from json import dumps\nprint(dumps([1]))",
            "import time\nprint(time.time() > 0)",
            "match {'a': 1}:\n    case {'a': v}:\n        print(v)",
            "match 1:\n    case int() as x:\n        print(x)",
            "match 1:\n    case int(real=r):\n        print(r)",
            "print(f'{1 / 3:.2f}', format(1 / 3, '.2f'), '%.2f' % (1 / 3))",
            "class A:\n    def area(self):\n        return 1\nprint(A().area())",
            "import json\nimport json\nprint(json.loads('1'))",
        ],
    )
    def test_safe_code_allowed(self, code):
        _validate_ast(code)  # must not raise

    @pytest.mark.skipif(
        platform.system() == "Windows",
        reason="resource limits and os.setsid are POSIX-only",
    )
    def test_limit_failure_does_not_skip_later_hardening(self, monkeypatch):
        import sys
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from alp.tools.code_interpreter import _child_limits

        fake_resource = SimpleNamespace(RLIMIT_CPU=1, RLIMIT_AS=2, RLIMIT_FSIZE=3)
        fake_resource.setrlimit = MagicMock(
            side_effect=[None, ValueError("unsupported"), None]
        )
        monkeypatch.setitem(sys.modules, "resource", fake_resource)
        setsid = MagicMock()
        monkeypatch.setattr("alp.tools.code_interpreter.os.setsid", setsid)

        _child_limits()

        setsid.assert_called_once_with()
        assert [call.args[0] for call in fake_resource.setrlimit.call_args_list] == [
            fake_resource.RLIMIT_CPU,
            fake_resource.RLIMIT_AS,
            fake_resource.RLIMIT_FSIZE,
        ]


@pytest.mark.parametrize(
    "code",
    [
        # Class whose positional pattern reads ``__globals__`` of any object.
        "import json\nclass T(type):\n"
        "    def __instancecheck__(cls, o):\n        return True\n"
        "P = T('P', (), {'__match_args__': ('__globals__',)})\n"
        "match json.loads:\n    case P(g):\n        print(g['codecs'])",
        "import json\nprint('{0.__globals__[codecs]}'.format(json.loads))",
        "import json\nprint(json.codecs.sys.modules['posix'].getcwd())",
        "b = (i for i in [0]).gi_frame.f_builtins\nprint(b['__import__']('os'))",
    ],
)
def test_escape_never_runs_in_the_child(code):
    from alp.tools.code_interpreter import CodeInterpreterTool

    result = CodeInterpreterTool().execute(code=code)
    assert result.success is False
    assert "Blocked by code validation" in result.content


def test_the_description_names_what_is_allowed():
    from alp.tools.code_interpreter import _ALLOWED_IMPORTS, CodeInterpreterTool

    description = CodeInterpreterTool().spec.description
    assert ", ".join(sorted(_ALLOWED_IMPORTS)) in description
    assert "f-string" in description
