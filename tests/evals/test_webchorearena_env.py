"""WebArena ``func:`` targets are parsed as helper calls, never evaluated."""

from __future__ import annotations

import pytest

from alp.evals.execution import webchorearena_env as env_mod
from alp.evals.execution.webchorearena_env import (
    WebChoreArenaTaskEnv,
    _parse_helper_call,
)

# A URL the agent under evaluation can navigate to. Substituted into the
# expression text and evaluated, it would run code in the harness process.
_HOSTILE_URL = "http://localhost:7770/a'+__import__('os').getcwd()+'"


class _FakePage:
    url = _HOSTILE_URL

    def goto(self, *args, **kwargs):
        raise AssertionError("no navigation expected")


def _env() -> WebChoreArenaTaskEnv:
    env = object.__new__(WebChoreArenaTaskEnv)
    env._page = _FakePage()
    return env


def test_parse_helper_call_accepts_literals_and_page():
    name, args = _parse_helper_call(" get_query_text(__page__, '.user', 3) ")
    assert name == "get_query_text"
    assert args == [env_mod._PAGE_ARG, ".user", 3]


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').getcwd()",
        "helper(__import__('os').getcwd())",
        "helper(url=__last_url__)",
        "helper(open)",
        "helper('a' + 'b')",
        "not a call",
    ],
)
def test_parse_helper_call_rejects_code(expr):
    with pytest.raises(ValueError):
        _parse_helper_call(expr)


def test_last_url_is_passed_as_data(monkeypatch):
    seen: list[str] = []

    def reddit_get_post_url(url: str) -> str:
        seen.append(url)
        return "last"

    monkeypatch.setitem(
        env_mod._PROGRAM_HTML_HELPERS, "reddit_get_post_url", reddit_get_post_url
    )
    result = _env()._call_program_helper("reddit_get_post_url('__last_url__')")

    assert result == "last"
    assert seen == [_HOSTILE_URL]


def test_page_placeholder_passes_the_live_page(monkeypatch):
    env = _env()
    monkeypatch.setitem(
        env_mod._PROGRAM_HTML_HELPERS,
        "get_query_text",
        lambda page, selector: "Alice" if page is env._page else "",
    )
    target = {
        "url": "last",
        "locator": "func:get_query_text(__page__, '.user-name')",
        "required_contents": {"exact_match": "Alice"},
    }
    assert env._eval_single_program_html(target) == 1.0


def test_unregistered_helper_scores_zero_without_running_anything():
    target = {
        "url": "func:reddit_get_post_url('__last_url__')",
        "locator": "",
        "required_contents": {"must_include": ["x"]},
    }
    assert _env()._eval_single_program_html(target) == 0.0
