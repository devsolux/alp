"""Validation of MCP server definitions (``alp.mcp.specs``)."""

from __future__ import annotations

import pytest

from alp.mcp.specs import (
    MAX_ARGS,
    MAX_ENV_VARS,
    ServerSecrets,
    ServerSpec,
    ServerSpecError,
    build_spec,
    display_url,
    join_url_query,
    merge_url_query,
    spec_from_config_entry,
    split_url_query,
    validate_env,
    validate_token,
    validate_url,
)


def _error_field(func, *args, **kwargs) -> str:
    with pytest.raises(ServerSpecError) as excinfo:
        func(*args, **kwargs)
    return excinfo.value.field


class TestStdio:
    def test_valid_spec_round_trips_through_catalog_json(self, tmp_path):
        spec = build_spec(
            name="  Files  ",
            transport="stdio",
            command="npx",
            args=["-y", "pkg@1.0.0", "a b"],
            cwd=str(tmp_path),
            env_keys=["B_KEY", "A_KEY", "A_KEY"],
            include_tools=["read", "read", "write"],
            exclude_tools=["write"],
        )
        assert spec.name == "Files"
        assert spec.args == ("-y", "pkg@1.0.0", "a b")
        assert spec.env_keys == ("A_KEY", "B_KEY")
        assert spec.include_tools == ("read", "write")
        config = spec.to_config()
        assert "env" not in config  # values are secrets, only names stored
        assert ServerSpec.from_catalog(spec.name, spec.transport, config) == spec

    @pytest.mark.parametrize(
        ("kwargs", "field"),
        [
            ({"command": ""}, "command"),
            ({"command": "a\nb"}, "command"),
            ({"command": "x\x00"}, "command"),
            ({"command": "x", "args": "not-a-list"}, "args"),
            ({"command": "x", "args": ["ok", 3]}, "args[1]"),
            ({"command": "x", "args": ["a"] * (MAX_ARGS + 1)}, "args"),
            ({"command": "x", "cwd": "relative/dir"}, "cwd"),
            ({"command": "x", "env_keys": ["1BAD"]}, "env"),
            ({"command": "x", "env_keys": ["A-B"]}, "env"),
            ({"command": "x", "include_tools": "echo"}, "include_tools"),
        ],
    )
    def test_invalid_fields_name_the_field(self, kwargs, field):
        assert _error_field(build_spec, name="n", transport="stdio", **kwargs) == field

    def test_missing_cwd_directory(self, tmp_path):
        assert (
            _error_field(
                build_spec,
                name="n",
                transport="stdio",
                command="x",
                cwd=str(tmp_path / "missing"),
            )
            == "cwd"
        )

    def test_relative_cwd_needs_base_dir(self, tmp_path):
        (tmp_path / "w").mkdir()
        spec = build_spec(
            name="n", transport="stdio", command="x", cwd="w", base_dir=tmp_path
        )
        assert spec.cwd == str((tmp_path / "w").resolve())


class TestHttp:
    @pytest.mark.parametrize(
        "url",
        ["https://mcp.example.com/mcp", "http://127.0.0.1:8080/mcp?x=1"],
    )
    def test_valid_urls(self, url):
        assert validate_url(url) == url

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://example.com",
            "https://",
            "https://user:pw@example.com/mcp",
            "https://example.com/mcp#frag",
            "https://exa mple.com",
            "https://example.com:99999/",
            "",
        ],
    )
    def test_invalid_urls(self, url):
        assert _error_field(validate_url, url) == "url"

    def test_auth_must_be_known(self):
        field = _error_field(
            build_spec,
            name="n",
            transport="streamable_http",
            url="https://a.example",
            auth="oauth",
        )
        assert field == "auth"

    @pytest.mark.parametrize("token", ["abc def", "tok\nen", "x" * 9000, ""])
    def test_invalid_tokens(self, token):
        assert _error_field(validate_token, token) == "token"

    def test_valid_token_is_stripped(self):
        assert validate_token("  ghp_abc.DEF-123=  ") == "ghp_abc.DEF-123="


def test_unknown_transport():
    assert _error_field(build_spec, name="n", transport="sse") == "transport"


def test_name_rules():
    assert _error_field(build_spec, name="", transport="stdio", command="x") == "name"
    assert (
        _error_field(build_spec, name="a\tb", transport="stdio", command="x") == "name"
    )
    assert (
        _error_field(build_spec, name="x" * 65, transport="stdio", command="x")
        == "name"
    )


def test_env_limits():
    with pytest.raises(ServerSpecError):
        validate_env({f"K{i}": "v" for i in range(MAX_ENV_VARS + 1)})
    assert validate_env({"EMPTY": ""}) == {"EMPTY": ""}
    assert _error_field(validate_env, {"K": 1}) == "env.K"


def test_permits_exclusion_wins():
    spec = ServerSpec(
        name="n",
        transport="stdio",
        command="x",
        include_tools=("a", "b"),
        exclude_tools=("b",),
    )
    assert spec.permits("a")
    assert not spec.permits("b")
    assert not spec.permits("c")
    assert ServerSpec(name="n", transport="stdio", command="x").permits("any")


class TestConfigEntries:
    def test_http_entry_with_token(self):
        spec, secrets = spec_from_config_entry(
            {"url": "https://a.example/mcp", "token": "t"}, index=2, base_dir=None
        )
        assert spec.name == "server-3"
        assert spec.auth == "bearer"
        assert secrets == ServerSecrets(token="t")

    def test_http_entry_query_is_kept_with_the_secrets(self):
        spec, secrets = spec_from_config_entry(
            {"url": "https://a.example/mcp?api_key=K&x=1"}, index=0, base_dir=None
        )
        assert spec.url == "https://a.example/mcp"
        assert "api_key" not in str(spec.to_config())
        assert secrets == ServerSecrets(query="api_key=K&x=1")

    def test_stdio_entry_with_env(self):
        spec, secrets = spec_from_config_entry(
            {"name": "s", "command": "prog", "env": {"K": "v"}}, index=0, base_dir=None
        )
        assert spec.env_keys == ("K",)
        assert secrets.env == {"K": "v"}

    @pytest.mark.parametrize(
        "entry",
        [
            {"name": "x"},
            {"url": "https://a.example", "command": "x"},
            "not-an-object",
        ],
    )
    def test_invalid_entries(self, entry):
        with pytest.raises(ServerSpecError):
            spec_from_config_entry(entry, index=0, base_dir=None)


def test_secrets_json_round_trip_and_garbage():
    secrets = ServerSecrets(token="t", env={"A": "1"}, query="k=v")
    assert ServerSecrets.from_json(secrets.to_json()) == secrets
    assert not ServerSecrets(query="k=v").is_empty()
    assert ServerSecrets.from_json(None).is_empty()
    assert ServerSecrets.from_json({"token": 5, "env": "x", "query": 1}).is_empty()


class TestUrlQuery:
    @pytest.mark.parametrize(
        ("url", "base", "query"),
        [
            ("https://a.example/mcp?k=v&x", "https://a.example/mcp", "k=v&x"),
            ("http://[::1]:9000/mcp", "http://[::1]:9000/mcp", ""),
            ("https://a.example?k=v", "https://a.example", "k=v"),
        ],
    )
    def test_split_and_join_round_trip(self, url, base, query):
        assert split_url_query(url) == (base, query)
        assert join_url_query(base, query or None) == url

    @pytest.mark.parametrize(
        ("query", "saved", "expected"),
        [
            ("k=***", "k=secret", "k=secret"),
            ("k=***&mode=fast", "k=secret&mode=slow", "k=secret&mode=fast"),
            ("k=new", "k=secret", "k=new"),
            ("flag&k=***", "k=s", "flag&k=s"),
            ("k=***&k=***", "k=1&k=2", "k=1&k=2"),
            ("", "k=secret", ""),
            ("a=1", None, "a=1"),
        ],
    )
    def test_masked_values_keep_the_saved_value(self, query, saved, expected):
        assert merge_url_query(query, saved) == expected

    @pytest.mark.parametrize(
        ("query", "saved"),
        [("k=***", None), ("other=***", "k=secret"), ("k=***&k=***", "k=1")],
    )
    def test_masked_value_without_a_saved_one_is_an_error(self, query, saved):
        assert _error_field(merge_url_query, query, saved) == "url"


@pytest.mark.parametrize(
    ("url", "kwargs", "expected"),
    [
        (
            "https://mcp.example.com/v1/mcp?api_key=SECRET&x",
            {},
            "https://mcp.example.com/v1/mcp?api_key=***&x",
        ),
        (
            "https://mcp.example.com:8443/secret-path?k=v",
            {"origin_only": True},
            "https://mcp.example.com:8443",
        ),
        ("http://[::1]:9000/mcp", {}, "http://[::1]:9000/mcp"),
    ],
)
def test_display_url_never_shows_secrets(url, kwargs, expected):
    assert display_url(url, **kwargs) == expected
