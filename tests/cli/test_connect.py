"""Tests for ``alp connect`` CLI command."""

from __future__ import annotations

import contextlib
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from alp.cli import cli


def test_connect_list_no_connectors() -> None:
    """--list with an empty registry shows a 'no connectors' message."""
    runner = CliRunner()
    with mock.patch(
        "alp.cli.connect_cmd.connect.__wrapped__"
        if hasattr(cli, "__wrapped__")
        else "alp.core.registry.ConnectorRegistry.items",
        return_value=(),
    ):
        with mock.patch(
            "alp.core.registry.ConnectorRegistry.items",
            return_value=(),
        ):
            result = runner.invoke(cli, ["connect", "--list"])

    assert result.exit_code == 0
    assert "No connectors registered" in result.output


def test_connect_list_with_connector(tmp_path: object) -> None:
    """--list with a connector registered shows it in the table."""
    runner = CliRunner()

    # Build a minimal mock connector class
    mock_cls = mock.MagicMock()
    mock_cls.auth_type = "filesystem"
    mock_instance = mock.MagicMock()
    mock_instance.is_connected.return_value = True
    mock_cls.return_value = mock_instance

    with mock.patch(
        "alp.core.registry.ConnectorRegistry.items",
        return_value=(("obsidian", mock_cls),),
    ):
        result = runner.invoke(cli, ["connect", "--list"])

    assert result.exit_code == 0
    assert "obsidian" in result.output


def test_connect_help() -> None:
    """--help exits 0 and mentions the word 'connect'."""
    runner = CliRunner()
    result = runner.invoke(cli, ["connect", "--help"])
    assert result.exit_code == 0
    assert "connect" in result.output.lower()


def _obsidian_class(settings: Path) -> type:
    from alp.connectors.obsidian import ObsidianConnector

    class Obsidian(ObsidianConnector):
        def __init__(self) -> None:
            super().__init__(settings_path=str(settings))

    return Obsidian


@pytest.mark.parametrize("path_first", [True, False])
def test_connect_specific_source(tmp_path: Path, path_first: bool) -> None:
    """A missing vault folder is an error with a non-zero exit status.

    Also a regression for the option order: `connect` was a click group, so
    an option after the source failed with "No such command '--path'"
    although the docs show `alp connect obsidian --path /path/to/vault`.
    """
    settings = tmp_path / "obsidian.json"
    missing = str(tmp_path / "no-such-vault")
    args = (
        ["connect", "--path", missing, "obsidian"]
        if path_first
        else ["connect", "obsidian", "--path", missing]
    )

    with _registry_with(_obsidian_class(settings)):
        result = CliRunner().invoke(cli, args)

    assert result.exit_code == 1, result.output
    assert "No such command" not in result.output
    assert "Could not connect obsidian: Folder not found" in result.output
    assert not settings.exists()


def test_connect_obsidian_saves_folder_with_set_path(tmp_path: Path) -> None:
    """Regression: the CLI only built a connector around the path, so the
    vault was neither validated the way the server does nor saved."""
    import json
    import stat

    settings = tmp_path / "obsidian.json"
    vault = tmp_path / "vault"
    vault.mkdir()

    with _registry_with(_obsidian_class(settings)):
        result = CliRunner().invoke(cli, ["connect", "obsidian", "--path", str(vault)])

    assert result.exit_code == 0, result.output
    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "path": str(vault.resolve())
    }
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600


def test_connect_obsidian_rejects_relative_path(tmp_path: Path) -> None:
    settings = tmp_path / "obsidian.json"

    with _registry_with(_obsidian_class(settings)):
        result = CliRunner().invoke(cli, ["connect", "obsidian", "--path", "vault"])

    assert result.exit_code == 1
    assert "not a relative path" in result.output
    assert not settings.exists()


def test_connect_whatsapp_needs_chat_exports(tmp_path: Path) -> None:
    from alp.connectors.whatsapp import WhatsAppConnector

    settings = tmp_path / "whatsapp.json"
    exports = tmp_path / "exports"
    exports.mkdir()

    class WhatsApp(WhatsAppConnector):
        def __init__(self) -> None:
            super().__init__(settings_path=str(settings))

    with _registry_with(WhatsApp):
        empty = CliRunner().invoke(cli, ["connect", "whatsapp", "--path", str(exports)])
        (exports / "Chat with Sam.txt").write_text("", encoding="utf-8")
        ok = CliRunner().invoke(cli, ["connect", "whatsapp", "--path", str(exports)])

    assert empty.exit_code == 1
    assert "No WhatsApp chat exports" in empty.output
    assert ok.exit_code == 0, ok.output
    assert settings.exists()


def _cli_folder(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    """Two vaults, for the connector with its settings in the config dir."""
    monkeypatch.setenv("ALP_HOME", str(tmp_path / "alp-home"))
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    return old, new


def test_connect_another_folder_replaces_the_index(tmp_path: Path, monkeypatch) -> None:
    """Regression: the new vault was synced from the old vault's watermark and
    the old notes stayed searchable. No operator session is involved: the CLI
    runs as the owner of the files."""
    from alp.connectors.obsidian import ObsidianConnector

    old, new = _cli_folder(monkeypatch, tmp_path)
    with _registry_with(ObsidianConnector):
        assert (
            CliRunner()
            .invoke(cli, ["connect", "obsidian", "--path", str(old)])
            .exit_code
            == 0
        )
        _seed_index("obsidian", "obsidian")
        try:
            same = CliRunner().invoke(cli, ["connect", "obsidian", "--path", f"{old}/"])
            assert same.exit_code == 0, same.output
            assert _chunk_count("obsidian") == 1
            assert _checkpoint("obsidian") is not None

            missing = CliRunner().invoke(
                cli, ["connect", "obsidian", "--path", str(tmp_path / "none")]
            )
            assert missing.exit_code == 1
            assert _chunk_count("obsidian") == 1

            result = CliRunner().invoke(
                cli, ["connect", "obsidian", "--path", str(new)]
            )

            assert result.exit_code == 0, result.output
            assert "Deleted what was indexed" in result.output
            assert _chunk_count("obsidian") == 0
            assert _checkpoint("obsidian") is None
        finally:
            _forget("obsidian", "obsidian")


def test_connect_another_folder_reports_a_failed_cleanup(
    tmp_path: Path, monkeypatch
) -> None:
    from alp.connectors.obsidian import ObsidianConnector
    from alp.connectors.store import KnowledgeStore

    old, new = _cli_folder(monkeypatch, tmp_path)

    def fail(self, sources):
        raise RuntimeError("disk is read-only")

    with _registry_with(ObsidianConnector):
        CliRunner().invoke(cli, ["connect", "obsidian", "--path", str(old)])
        monkeypatch.setattr(KnowledgeStore, "delete_by_sources", fail)
        result = CliRunner().invoke(cli, ["connect", "obsidian", "--path", str(new)])

    assert result.exit_code == 1
    assert "disk is read-only" in result.output
    assert "--disconnect obsidian" in result.output


def test_connect_folder_requires_path() -> None:
    fake = _fake("filesystem", set_path=None)

    with _registry_with(fake):
        result = CliRunner().invoke(cli, ["connect", "obsidian"])

    assert result.exit_code == 2
    assert "requires a --path" in result.output
    assert fake.calls == []


def _source_connector(connector_id: str, source: str, *, connected: bool = False):
    """A connector class that owns one KnowledgeStore *source*."""

    class Connector:
        auth_type = "token"
        indexed_sources = (source,)
        disconnected: list[str] = []

        def is_connected(self) -> bool:
            return connected

        def disconnect(self) -> None:
            type(self).disconnected.append(connector_id)

        def knowledge_sources(self) -> tuple[str, ...]:
            return (source,)

    Connector.connector_id = connector_id
    return Connector


def _seed_index(source: str, connector_id: str) -> None:
    """Index one chunk for *source* and save a checkpoint for *connector_id*."""
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    with KnowledgeStore() as store:
        store.store(
            content=f"{source} sentinel",
            source=source,
            doc_type="note",
            doc_id=f"{source}:sentinel",
        )
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            engine._save_checkpoint(connector_id, 3, cursor="old-cursor")


def _chunk_count(source: str) -> int:
    from alp.connectors.store import KnowledgeStore

    with KnowledgeStore() as store:
        row = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge_chunks WHERE source = ?", (source,)
        ).fetchone()
    return int(row[0])


def _checkpoint(connector_id: str) -> dict | None:
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    with KnowledgeStore() as store:
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            return engine.get_checkpoint(connector_id)


def _forget(source: str, connector_id: str) -> None:
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    with KnowledgeStore() as store:
        store.delete_by_source(source)
        with SyncEngine(pipeline=IngestionPipeline(store=store)) as engine:
            engine.reset_checkpoint(connector_id)


def test_connect_disconnect_purges_indexed_data_and_checkpoint() -> None:
    """Regression: --disconnect deleted only the credentials. The indexed
    chunks stayed searchable and the checkpoint made a reconnect resume from
    the old cursor, unlike ``POST /v1/connectors/{id}/disconnect``."""
    from alp.core.registry import ConnectorRegistry

    notes = _source_connector("cli_notes", "cli_notes_src")
    ConnectorRegistry.register_value("cli_notes", notes)
    _seed_index("cli_notes_src", "cli_notes")
    try:
        result = CliRunner().invoke(cli, ["connect", "--disconnect", "cli_notes"])

        assert result.exit_code == 0, result.output
        assert notes.disconnected == ["cli_notes"]
        assert _chunk_count("cli_notes_src") == 0
        assert _checkpoint("cli_notes") is None
        assert "deleted its indexed data" in result.output
    finally:
        _forget("cli_notes_src", "cli_notes")


def test_connect_disconnect_keeps_a_source_a_connected_peer_shares() -> None:
    """Like Gmail's two connections: the shared source stays while the other
    one is connected; the checkpoint of the disconnected one still goes."""
    from alp.core.registry import ConnectorRegistry

    app_password = _source_connector("cli_mail_imap", "cli_mail_src")
    oauth = _source_connector("cli_mail_oauth", "cli_mail_src", connected=True)
    ConnectorRegistry.register_value("cli_mail_imap", app_password)
    ConnectorRegistry.register_value("cli_mail_oauth", oauth)
    _seed_index("cli_mail_src", "cli_mail_imap")
    try:
        result = CliRunner().invoke(cli, ["connect", "--disconnect", "cli_mail_imap"])

        assert result.exit_code == 0, result.output
        assert _chunk_count("cli_mail_src") == 1
        assert _checkpoint("cli_mail_imap") is None
        assert "Kept indexed cli_mail_src data" in result.output
    finally:
        _forget("cli_mail_src", "cli_mail_imap")


def test_connect_disconnect_purge_failure_exits_1_and_keeps_checkpoint(
    monkeypatch,
) -> None:
    from alp.connectors.store import KnowledgeStore
    from alp.core.registry import ConnectorRegistry

    ConnectorRegistry.register_value(
        "cli_fail", _source_connector("cli_fail", "cli_fail_src")
    )
    _seed_index("cli_fail_src", "cli_fail")

    def fail(self, sources):
        raise RuntimeError("disk is read-only")

    try:
        with monkeypatch.context() as mp:
            mp.setattr(KnowledgeStore, "delete_by_sources", fail)
            result = CliRunner().invoke(cli, ["connect", "--disconnect", "cli_fail"])

        assert result.exit_code == 1
        assert "deleting its indexed data failed: disk is read-only" in result.output
        assert _chunk_count("cli_fail_src") == 1
        checkpoint = _checkpoint("cli_fail")
        assert checkpoint is not None
        assert checkpoint["cursor"] == "old-cursor"
    finally:
        _forget("cli_fail_src", "cli_fail")


def test_connect_disconnect_unknown_source_exits_1() -> None:
    result = CliRunner().invoke(cli, ["connect", "--disconnect", "no_such_source"])

    assert result.exit_code == 1
    assert "Unknown source: no_such_source" in result.output


def test_connect_token_is_owner_only_and_not_copied_to_cwd(tmp_path) -> None:
    """A personal access token goes through ``set_token`` and is written 0600.

    Guards against writing ``connectors/<source>.json`` with the process
    umask (usually world-readable), against a second copy in the working
    directory, and against echoing the token typed at the hidden prompt.
    """
    import os
    import stat

    from alp.connectors.oura import OuraConnector

    token_file = tmp_path / "home" / "connectors" / "oura.json"
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    class Oura(OuraConnector):
        def __init__(self) -> None:
            super().__init__(token_path=str(token_file))

    runner = CliRunner()
    old_cwd = os.getcwd()
    os.chdir(work_dir)
    try:
        with (
            _registry_with(Oura),
            _interactive(),
            mock.patch(
                "alp.connectors.oura._oura_api_get", return_value={"id": "me"}
            ) as validate,
        ):
            result = runner.invoke(cli, ["connect", "oura"], input="pat-secret\n")
    finally:
        os.chdir(old_cwd)

    assert result.exit_code == 0, result.output
    assert "oura connected" in result.output
    assert "pat-secret" not in result.output
    validate.assert_called_once_with("pat-secret", "personal_info")
    assert token_file.read_text(encoding="utf-8").count("pat-secret") == 1
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert list(work_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# Connect flows go through the connector's own methods
# ---------------------------------------------------------------------------


def _registry_with(connector_cls: type) -> contextlib.ExitStack:
    """Make every registry lookup return *connector_cls*."""
    stack = contextlib.ExitStack()
    stack.enter_context(
        mock.patch("alp.core.registry.ConnectorRegistry.contains", return_value=True)
    )
    stack.enter_context(
        mock.patch(
            "alp.core.registry.ConnectorRegistry.get", return_value=connector_cls
        )
    )
    return stack


def _interactive(value: bool = True):
    """CliRunner's stdin is not a terminal; pretend it is (or is not)."""
    return mock.patch("alp.cli.connect_cmd._interactive", return_value=value)


def _fake(auth_type: str, **methods):
    """A minimal connector class recording calls to *methods*."""
    calls: list[tuple[str, tuple, dict]] = []

    def recorder(name, effect):
        def method(self, *args, **kwargs):
            calls.append((name, args, kwargs))
            if isinstance(effect, Exception):
                raise effect
            return effect

        return method

    attrs = {
        "auth_type": auth_type,
        "calls": calls,
        "is_connected": lambda self: False,
    }
    for name, effect in methods.items():
        attrs[name] = recorder(name, effect)
    return type("FakeConnector", (), attrs)


def test_connect_github_token_uses_set_token_from_env(monkeypatch) -> None:
    """Regression: the CLI wrote ``github_notifications.json`` itself, while
    the connector reads ``github.json`` after validating the token."""
    fake = _fake("token", set_token=None)
    monkeypatch.setenv("GH_PAT", "ghp_example")

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "github_notifications", "--token-env", "GH_PAT"]
        )

    assert result.exit_code == 0, result.output
    assert fake.calls == [("set_token", ("ghp_example",), {})]
    assert "ghp_example" not in result.output


def test_connect_weather_configures_key_and_location(tmp_path, monkeypatch) -> None:
    """Regression: Weather needs ``api_key`` and ``location``, not ``token``."""
    import json

    from alp.connectors.weather import WeatherConnector

    path = tmp_path / "weather.json"

    class Weather(WeatherConnector):
        def __init__(self) -> None:
            super().__init__(token_path=str(path))

    monkeypatch.setenv("OWM_KEY", "owm-secret")
    with (
        _registry_with(Weather),
        _interactive(False),
        mock.patch("alp.connectors.weather.fetch_weather") as fetch,
    ):
        result = CliRunner().invoke(
            cli,
            [
                "connect",
                "weather",
                "--location",
                "Berlin,DE",
                "--token-env",
                "OWM_KEY",
            ],
        )

    assert result.exit_code == 0, result.output
    fetch.assert_called_once()
    assert fetch.call_args.kwargs["api_key"] == "owm-secret"
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "api_key": "owm-secret",
        "location": "Berlin,DE",
    }


def test_connect_weather_without_location_fails_non_interactively(
    tmp_path, monkeypatch
) -> None:
    fake = _fake("token", configure=None)
    monkeypatch.setenv("OWM_KEY", "owm-secret")

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "weather", "--token-env", "OWM_KEY"]
        )

    assert result.exit_code == 2
    assert "--location" in result.output
    assert fake.calls == []


def test_connect_pasted_token_dropbox_via_handle_callback(
    tmp_path, monkeypatch
) -> None:
    """Regression: oauth connectors without a provider printed "No OAuth
    provider configured" instead of asking for the pasted token."""
    import json
    import stat

    from alp.connectors.dropbox import DropboxConnector

    path = tmp_path / "dropbox.json"

    class Dropbox(DropboxConnector):
        def __init__(self) -> None:
            super().__init__(credentials_path=str(path))

    checked: list[str] = []
    monkeypatch.setattr(
        "alp.connectors.dropbox._dropbox_api_check_token", checked.append
    )
    monkeypatch.setenv("DROPBOX_TOKEN", "sl.pasted")
    with _registry_with(Dropbox), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "dropbox", "--token-env", "DROPBOX_TOKEN"]
        )

    assert result.exit_code == 0, result.output
    assert "No OAuth provider" not in result.output
    assert checked == ["sl.pasted"]
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "sl.pasted"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_connect_notion_refused_secret_exits_1_and_saves_nothing(
    tmp_path, monkeypatch
) -> None:
    """Regression: the Notion secret was saved without a check."""
    from alp.connectors.notion import NotionConnector, NotionTokenError

    path = tmp_path / "notion.json"

    class Notion(NotionConnector):
        def __init__(self) -> None:
            super().__init__(credentials_path=str(path))

    def refuse(token: str) -> None:
        raise NotionTokenError("Notion rejected the integration secret.")

    monkeypatch.setattr("alp.connectors.notion._notion_api_check_token", refuse)
    monkeypatch.setenv("NOTION_TOKEN", "ntn_refused_secret")
    with _registry_with(Notion), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "notion", "--token-env", "NOTION_TOKEN"]
        )

    assert result.exit_code == 1
    assert "Notion rejected the integration secret" in result.output
    assert "ntn_refused_secret" not in result.output
    assert not path.exists()


@pytest.mark.parametrize("source", ["notion", "slack", "granola"])
def test_connect_pasted_token_prompts_hidden(source: str) -> None:
    fake = _fake("oauth", handle_callback=None)

    with _registry_with(fake), _interactive():
        result = CliRunner().invoke(cli, ["connect", source], input="s3cret-value\n")

    assert result.exit_code == 0, result.output
    assert fake.calls == [("handle_callback", ("s3cret-value",), {})]
    assert "s3cret-value" not in result.output


def test_connect_pasted_token_rejected_exits_non_zero() -> None:
    fake = _fake(
        "oauth",
        handle_callback=ValueError("Bot tokens (xoxb-) can't read DMs."),
    )

    with _registry_with(fake), _interactive():
        result = CliRunner().invoke(cli, ["connect", "slack"], input="xoxb-secret\n")

    assert result.exit_code == 1
    assert "Could not connect slack: Bot tokens (xoxb-) can't read DMs." in (
        result.output
    )
    assert "xoxb-secret" not in result.output


def test_connect_gmail_imap_email_and_app_password(monkeypatch) -> None:
    fake = _fake("oauth", connect_with_credentials=None)
    monkeypatch.setenv("APP_PW", "abcd efgh ijkl mnop")

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli,
            [
                "connect",
                "gmail_imap",
                "--email",
                "you@example.com",
                "--password-env",
                "APP_PW",
            ],
        )

    assert result.exit_code == 0, result.output
    # Gmail always uses its own host: no server settings are passed.
    assert fake.calls == [
        ("connect_with_credentials", ("you@example.com", "abcd efgh ijkl mnop"), {})
    ]


def test_connect_email_prompts_hide_only_the_password() -> None:
    fake = _fake("oauth", connect_with_credentials=None)

    with _registry_with(fake), _interactive():
        result = CliRunner().invoke(
            cli, ["connect", "gmail_imap"], input="me@example.com\napp-pass\n"
        )

    assert result.exit_code == 0, result.output
    assert fake.calls == [
        ("connect_with_credentials", ("me@example.com", "app-pass"), {})
    ]
    assert "me@example.com" in result.output
    assert "app-pass" not in result.output


def test_connect_imap_passes_server_settings(monkeypatch) -> None:
    fake = _fake("oauth", connect_with_credentials=None)
    monkeypatch.setenv("IMAP_PW", "app-pass")

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli,
            [
                "connect",
                "imap",
                "--email",
                "me@example.org",
                "--password-env",
                "IMAP_PW",
                "--host",
                "mail.example.org",
                "--port",
                "143",
                "--security",
                "starttls",
            ],
        )

    assert result.exit_code == 0, result.output
    assert fake.calls == [
        (
            "connect_with_credentials",
            ("me@example.org", "app-pass"),
            {
                "imap_host": "mail.example.org",
                "imap_port": 143,
                "imap_security": "starttls",
            },
        )
    ]


@pytest.mark.parametrize(
    "source,extra",
    [
        # Only `imap` applies the public-address check to a user-chosen host.
        ("gmail_imap", ["--host", "10.0.0.5"]),
        ("outlook", ["--port", "143"]),
        ("notion", ["--email", "me@example.com"]),
        ("oura", ["--location", "Berlin"]),
    ],
)
def test_connect_rejects_options_the_flow_does_not_use(
    source: str, extra: list[str]
) -> None:
    fake = _fake(
        "token" if source == "oura" else "oauth",
        connect_with_credentials=None,
        set_token=None,
    )
    if source == "notion":
        fake = _fake("oauth", handle_callback=None)

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(cli, ["connect", source, *extra])

    assert result.exit_code == 2
    assert f"{extra[0]} does not apply to {source}" in result.output
    assert fake.calls == []


def test_connect_secret_required_when_not_interactive() -> None:
    fake = _fake("oauth", connect_with_credentials=None)

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "gmail_imap", "--email", "you@example.com"]
        )

    assert result.exit_code == 2
    assert "pass --password-env NAME" in result.output
    assert fake.calls == []


def test_connect_token_env_must_be_set(monkeypatch) -> None:
    fake = _fake("oauth", handle_callback=None)
    monkeypatch.delenv("UNSET_TOKEN_VAR", raising=False)

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "notion", "--token-env", "UNSET_TOKEN_VAR"]
        )

    assert result.exit_code == 2
    assert "UNSET_TOKEN_VAR: the variable is not set" in result.output
    assert fake.calls == []


def test_connect_oauth_provider_prompts_secret_hidden() -> None:
    fake = _fake("oauth")

    with (
        _registry_with(fake),
        _interactive(),
        mock.patch("alp.connectors.oauth.get_client_credentials", return_value=None),
        mock.patch("alp.connectors.oauth.save_client_credentials") as save,
        mock.patch("alp.connectors.oauth.run_connector_oauth") as run,
    ):
        result = CliRunner().invoke(
            cli, ["connect", "spotify"], input="client-id\nclient-secret\n"
        )

    assert result.exit_code == 0, result.output
    assert "client-secret" not in result.output
    assert save.call_args.args[1:] == ("client-id", "client-secret")
    run.assert_called_once_with("spotify", "client-id", "client-secret")


def test_connect_oauth_provider_without_client_non_interactive() -> None:
    fake = _fake("oauth")

    with (
        _registry_with(fake),
        _interactive(False),
        mock.patch("alp.connectors.oauth.get_client_credentials", return_value=None),
        mock.patch("alp.connectors.oauth.run_connector_oauth") as run,
    ):
        result = CliRunner().invoke(cli, ["connect", "strava"])

    assert result.exit_code == 2
    assert "ALP_STRAVA_CLIENT_ID" in result.output
    run.assert_not_called()


def test_connect_outlook_signs_in_with_microsoft() -> None:
    """Outlook asks for the app registration, then runs Microsoft's consent
    flow; it no longer asks for an email address and app password."""
    fake = _fake("oauth", connect_with_credentials=None)

    with (
        _registry_with(fake),
        _interactive(),
        mock.patch("alp.connectors.oauth.get_client_credentials", return_value=None),
        mock.patch("alp.connectors.oauth.save_client_credentials") as save,
        mock.patch("alp.connectors.oauth.run_connector_oauth") as run,
    ):
        result = CliRunner().invoke(
            cli, ["connect", "outlook"], input="app-client-id\napp-secret\n"
        )

    assert result.exit_code == 0, result.output
    assert "app-secret" not in result.output
    assert "Mail.Read" in result.output
    assert "Email address" not in result.output
    provider = save.call_args.args[0]
    assert provider.name == "microsoft"
    assert save.call_args.args[1:] == ("app-client-id", "app-secret")
    run.assert_called_once_with("outlook", "app-client-id", "app-secret")
    assert fake.calls == []


def test_connect_outlook_without_client_non_interactive() -> None:
    fake = _fake("oauth")

    with (
        _registry_with(fake),
        _interactive(False),
        mock.patch("alp.connectors.oauth.get_client_credentials", return_value=None),
        mock.patch("alp.connectors.oauth.run_connector_oauth") as run,
    ):
        result = CliRunner().invoke(cli, ["connect", "outlook"])

    assert result.exit_code == 2
    assert "ALP_MICROSOFT_CLIENT_ID" in result.output
    run.assert_not_called()


def test_connect_outlook_refuses_email_options() -> None:
    fake = _fake("oauth", connect_with_credentials=None)

    with _registry_with(fake), _interactive(False):
        result = CliRunner().invoke(
            cli, ["connect", "outlook", "--email", "me@example.com"]
        )

    assert result.exit_code == 2
    assert "--email does not apply to outlook" in result.output
    assert fake.calls == []


def test_connect_already_connected_does_not_prompt() -> None:
    fake = _fake("oauth", handle_callback=None)
    fake.is_connected = lambda self: True

    with _registry_with(fake), _interactive():
        result = CliRunner().invoke(cli, ["connect", "notion"])

    assert result.exit_code == 0, result.output
    assert "already connected" in result.output
    assert "alp connect --disconnect notion" in result.output
    assert fake.calls == []


def test_connect_unknown_source_exits_non_zero() -> None:
    with mock.patch("alp.core.registry.ConnectorRegistry.contains", return_value=False):
        result = CliRunner().invoke(cli, ["connect", "nope"])

    assert result.exit_code == 1
    assert "Unknown source: nope" in result.output


# ---------------------------------------------------------------------------
# Local connectors: `alp connect <id>` is the user's opt-in
# ---------------------------------------------------------------------------


@pytest.fixture
def no_local_opt_in():
    """Start and end without opt-ins: ALP_HOME is shared by the session."""
    from alp.connectors import _local_access

    for connector_id in ("hackernews", "apple_notes"):
        _local_access.revoke(connector_id)
    yield _local_access
    for connector_id in ("hackernews", "apple_notes"):
        _local_access.revoke(connector_id)


def test_connect_local_stores_the_opt_in(no_local_opt_in) -> None:
    """Regression: local connectors were connected without the user asking,
    and `alp connect <local id>` only printed a status."""
    from alp.connectors.hackernews import HackerNewsConnector

    with _registry_with(HackerNewsConnector):
        result = CliRunner().invoke(cli, ["connect", "hackernews"])

    assert result.exit_code == 0, result.output
    assert "hackernews connected." in result.output
    assert no_local_opt_in.granted("hackernews") is True
    assert HackerNewsConnector().is_connected() is True


def test_connect_local_refusal_exits_1_with_the_problem(
    no_local_opt_in, tmp_path: Path, monkeypatch
) -> None:
    from alp.connectors import _apple
    from alp.connectors.apple_notes import AppleNotesConnector

    monkeypatch.setattr(_apple, "is_macos", lambda: True)

    class Notes(AppleNotesConnector):
        def __init__(self) -> None:
            super().__init__(db_path=str(tmp_path / "missing" / "NoteStore.sqlite"))

    with _registry_with(Notes):
        result = CliRunner().invoke(cli, ["connect", "apple_notes"])

    assert result.exit_code == 1
    assert "Could not connect apple_notes: The Notes data was not found" in (
        result.output
    )
    assert no_local_opt_in.granted("apple_notes") is False


def test_connect_disconnect_local_revokes_the_opt_in(no_local_opt_in) -> None:
    from alp.connectors.hackernews import HackerNewsConnector

    no_local_opt_in.grant("hackernews")
    with _registry_with(HackerNewsConnector):
        result = CliRunner().invoke(cli, ["connect", "--disconnect", "hackernews"])

    assert result.exit_code == 0, result.output
    assert "Disconnected hackernews" in result.output
    assert no_local_opt_in.granted("hackernews") is False


def test_connect_list_shows_the_local_opt_in(no_local_opt_in) -> None:
    from alp.connectors.hackernews import HackerNewsConnector

    with mock.patch(
        "alp.core.registry.ConnectorRegistry.items",
        return_value=(("hackernews", HackerNewsConnector),),
    ):
        before = CliRunner().invoke(cli, ["connect", "--list"])
        no_local_opt_in.grant("hackernews")
        after = CliRunner().invoke(cli, ["connect", "--list"])

    assert before.exit_code == 0 and after.exit_code == 0
    assert "disconnected" in before.output
    assert "alp connect <source>" in before.output
    assert "disconnected" not in after.output and "connected" in after.output
    assert "alp connect <source>" not in after.output


def test_connect_news_rss_keeps_its_feed_list_as_the_opt_in(no_local_opt_in) -> None:
    """RSS is local too, but its saved feeds are its opt-in: no opt-in file."""
    from alp.connectors.news_rss import NewsRSSConnector

    with _registry_with(NewsRSSConnector):
        result = CliRunner().invoke(cli, ["connect", "news_rss"])

    assert result.exit_code == 0, result.output
    assert "news_rss status:" in result.output
    assert "news_rss connected." not in result.output


# ---------------------------------------------------------------------------
# --sync and the sync status in --list
# ---------------------------------------------------------------------------


def _syncing(connector_id: str, **attrs):
    """A connected source that yields one note, or raises ``error``."""
    from alp.connectors._stubs import BaseConnector, Document, SyncStatus

    class Connector(BaseConnector):
        error: Exception | None = None
        problem: str | None = None
        connected = True

        def is_connected(self) -> bool:
            return self.connected

        def disconnect(self) -> None:
            pass

        def sync(self, *, since=None, cursor=None):
            if self.error is not None:
                raise self.error
            yield Document(
                doc_id=f"{connector_id}:1",
                source=connector_id,
                doc_type="note",
                content=f"text of {connector_id}",
            )

        def sync_status(self) -> SyncStatus:
            return SyncStatus(error=self.problem)

    Connector.connector_id = connector_id
    Connector.display_name = connector_id
    Connector.auth_type = "token"
    for name, value in attrs.items():
        setattr(Connector, name, value)
    return Connector


@pytest.fixture
def sources(monkeypatch):
    """Replace the registry with the given sources; forget what they index."""
    from alp.core.registry import ConnectorRegistry

    # Syncing must not look for an embedding model on this computer.
    monkeypatch.setattr("alp.tools.storage.embeddings.available_embedder", lambda: None)
    used: list[str] = []

    def register(**connectors: type) -> None:
        used.extend(connectors)
        for method, value in {
            "contains": lambda key: key in connectors,
            "get": lambda key: connectors[key],
            "keys": lambda: tuple(connectors),
            "items": lambda: tuple(connectors.items()),
        }.items():
            monkeypatch.setattr(ConnectorRegistry, method, value)

    yield register
    for name in used:
        _forget(name, name)


def test_connect_sync_runs_every_connected_source(sources) -> None:
    """Regression: --sync printed "Sync not yet implemented in CLI" and exited 0."""
    sources(
        cli_notes=_syncing("cli_notes"),
        cli_mail=_syncing("cli_mail"),
        cli_off=_syncing("cli_off", connected=False),
        cli_docs=_syncing("cli_docs", syncs=False),
    )

    first = CliRunner().invoke(cli, ["connect", "--sync"])
    again = CliRunner().invoke(cli, ["connect", "--sync"])

    assert first.exit_code == 0, first.output
    assert "cli_notes: 1 new or changed chunk indexed" in first.output
    assert "cli_mail: 1 new or changed chunk indexed" in first.output
    assert "cli_off" not in first.output and "cli_docs" not in first.output
    assert _chunk_count("cli_notes") == _chunk_count("cli_mail") == 1
    assert "cli_notes: 0 new or changed chunks indexed" in again.output


@pytest.mark.parametrize("args", [["cli_notes", "--sync"], ["--sync", "cli_notes"]])
def test_connect_sync_one_source(sources, args: list[str]) -> None:
    sources(cli_notes=_syncing("cli_notes"), cli_mail=_syncing("cli_mail"))

    result = CliRunner().invoke(cli, ["connect", *args])

    assert result.exit_code == 0, result.output
    assert _chunk_count("cli_notes") == 1
    assert _chunk_count("cli_mail") == 0


def test_connect_sync_reports_a_failure_and_syncs_the_rest(sources) -> None:
    sources(
        cli_bad=_syncing("cli_bad", error=RuntimeError("401 for url https://x")),
        cli_notes=_syncing("cli_notes"),
        cli_feeds=_syncing("cli_feeds", problem="Could not fetch Tech: HTTP 404"),
    )

    result = CliRunner().invoke(cli, ["connect", "--sync"])

    assert result.exit_code == 1
    assert "cli_bad: Authentication failed" in result.output
    assert "https://x" not in result.output
    assert "Sync failed for cli_bad." in result.output
    assert _chunk_count("cli_notes") == 1
    # A source that reached only a part of its data is not a failed one.
    assert "cli_feeds: Could not fetch Tech: HTTP 404" in result.output


def test_connect_sync_with_nothing_connected(sources) -> None:
    sources(cli_off=_syncing("cli_off", connected=False))

    result = CliRunner().invoke(cli, ["connect", "--sync"])

    assert result.exit_code == 0
    assert "No connected source to sync" in result.output


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        (["cli_off"], 1, "cli_off is not connected. Run `alp connect cli_off`"),
        (["cli_docs"], 1, "cli_docs only gives agents tools"),
        (["nope"], 1, "Unknown source: nope"),
        (["cli_off", "--path", "/tmp"], 2, "--path does not apply to --sync"),
    ],
)
def test_connect_sync_refuses_a_source_it_cannot_sync(
    sources, args: list[str], code: int, message: str
) -> None:
    sources(
        cli_off=_syncing("cli_off", connected=False),
        cli_docs=_syncing("cli_docs", syncs=False),
    )

    result = CliRunner().invoke(cli, ["connect", "--sync", *args])

    assert result.exit_code == code, result.output
    assert message in result.output


def test_connect_list_shows_when_each_source_last_synced(sources) -> None:
    """Regression: the help promised a sync status the list did not show."""
    import re

    sources(
        cli_bad=_syncing("cli_bad", error=RuntimeError("the disk is full")),
        cli_notes=_syncing("cli_notes"),
        cli_feeds=_syncing("cli_feeds", problem="Could not fetch Tech: HTTP 404"),
        cli_docs=_syncing("cli_docs", syncs=False),
    )
    before = CliRunner().invoke(cli, ["connect", "--list"])
    CliRunner().invoke(cli, ["connect", "--sync"])
    after = CliRunner().invoke(cli, ["connect", "--list"])

    def row(output: str, source: str) -> str:
        return next(line for line in output.splitlines() if f" {source} " in line)

    assert before.exit_code == 0 and after.exit_code == 0, after.output
    assert "never" in row(before.output, "cli_notes")
    assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d", row(after.output, "cli_notes"))
    assert "never" in row(after.output, "cli_bad")
    assert "Last sync of cli_bad: the disk is full" in after.output
    assert "never" not in row(after.output, "cli_feeds")
    assert "Last sync of cli_feeds: Could not fetch Tech: HTTP 404" in after.output
    assert "never" not in row(after.output, "cli_docs")
