"""Tests for the ``alp agents`` CLI commands."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from alp.agents.manager import AgentManager
from alp.agents.scheduler import AgentScheduler
from alp.cli import cli
from alp.core.config import ALPConfig
from alp.core.types import Trace
from alp.traces.store import TraceStore


class TestAgentCmd:
    def test_agent_list_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "list", "--help"])
        assert result.exit_code == 0

    def test_agent_list_error_with_markup_chars_does_not_crash(self) -> None:
        """Regression for #297.

        When ``_get_manager()`` (or anything in the body) raises an
        exception whose message contains Rich markup metacharacters like
        ``[...]``, the error handler must not re-parse that text as markup
        and blow up with a secondary MarkupError traceback. The command
        should print a clean one-line error instead.
        """
        # A message with bracketed text is what triggers the MarkupError
        # when fed to console.print() unescaped.
        boom = RuntimeError("DB locked at [/var/run/x] not a [valid] tag")
        with patch("alp.cli.agent_cmd._get_manager", side_effect=boom):
            result = CliRunner().invoke(cli, ["agents", "list"])
        # No traceback / unhandled exception leaked through.
        assert result.exception is None, result.output
        # The raw message (brackets intact) is surfaced to the user.
        assert "DB locked at [/var/run/x] not a [valid] tag" in result.output

    def test_agent_list_status_without_style_renders_plain(self) -> None:
        """A status with no entry in the style map must not break the table.

        ``budget_exceeded`` and ``needs_attention`` are real agent statuses
        that have no style. A cell built as ``[]status[/]`` is rejected by
        Rich ("closing tag '[/]' ... has nothing to close"), which would fail
        the whole listing as soon as one agent needed attention.
        """
        mgr = MagicMock()
        mgr.list_agents.return_value = [
            {
                "id": "a1",
                "name": "digest",
                "agent_type": "monitor_operative",
                "status": "budget_exceeded",
            },
            {
                "id": "a2",
                "name": "watcher",
                "agent_type": "monitor_operative",
                "status": "needs_attention",
            },
            {
                "id": "a3",
                "name": "idler",
                "agent_type": "monitor_operative",
                "status": "idle",
            },
        ]
        mgr.list_tasks.return_value = []
        mgr.list_channel_bindings.return_value = []
        with patch("alp.cli.agent_cmd._get_manager", return_value=mgr):
            result = CliRunner().invoke(cli, ["agents", "list"])
        assert result.exception is None, result.output
        assert result.exit_code == 0
        assert "Error:" not in result.output
        for status in ("budget_exceeded", "needs_attention", "idle"):
            assert status in result.output

    def test_agent_info_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "info", "--help"])
        assert result.exit_code == 0

    def test_agent_group_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "--help"])
        assert result.exit_code == 0
        assert "list" in result.output
        assert "info" in result.output


class TestNewAgentCommands:
    def test_launch_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "launch", "--help"])
        assert result.exit_code == 0

    def test_start_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "start", "--help"])
        assert result.exit_code == 0

    def test_stop_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "stop", "--help"])
        assert result.exit_code == 0

    def test_run_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "run", "--help"])
        assert result.exit_code == 0

    def test_status_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "status", "--help"])
        assert result.exit_code == 0

    def test_status_shows_tokens_and_the_token_budget(self) -> None:
        mgr = MagicMock()
        mgr.list_agents.return_value = [
            {
                "id": "a1",
                "name": "researcher",
                "status": "idle",
                "config": {"max_total_tokens": 50_000},
                "total_tokens": 12_300,
                "total_runs": 3,
            },
            {
                "id": "a2",
                "name": "watcher",
                "status": "idle",
                "config": {},
                "total_tokens": 1_540,
                "total_runs": 1,
            },
        ]
        with patch("alp.cli.agent_cmd._get_manager", return_value=mgr):
            result = CliRunner().invoke(cli, ["agents", "status"])
        assert result.exit_code == 0, result.output
        assert "Tokens" in result.output
        assert "12.3K/50K (24%)" in result.output
        assert "1.5K" in result.output
        assert "$" not in result.output

    def test_logs_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "logs", "--help"])
        assert result.exit_code == 0

    def test_daemon_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "daemon", "--help"])
        assert result.exit_code == 0

    def test_watch_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "watch", "--help"])
        assert result.exit_code == 0

    def test_recover_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "recover", "--help"])
        assert result.exit_code == 0

    def test_errors_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "errors", "--help"])
        assert result.exit_code == 0

    def test_ask_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "ask", "--help"])
        assert result.exit_code == 0

    def test_instruct_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "instruct", "--help"])
        assert result.exit_code == 0

    def test_messages_help(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "messages", "--help"])
        assert result.exit_code == 0

    def test_agents_group_has_new_commands(self) -> None:
        result = CliRunner().invoke(cli, ["agents", "--help"])
        assert result.exit_code == 0
        cmds = (
            "launch",
            "start",
            "stop",
            "run",
            "status",
            "logs",
            "daemon",
            "watch",
            "recover",
            "errors",
            "ask",
            "instruct",
            "messages",
        )
        for cmd in cmds:
            assert cmd in result.output, f"Missing command: {cmd}"


class TestAgentAccessCommands:
    """``alp agents create/grant/revoke/access/ungranted/delete``."""

    import pytest as _pytest

    @_pytest.fixture
    def env(self, tmp_path):
        from alp.agents.manager import AgentManager
        from alp.agents.service import AgentService

        mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
        service = AgentService(
            mgr,
            config_servers=lambda: ["github"],
            connector_status=lambda cid: "connected" if cid == "gmail" else "unknown",
            agent_type_known=lambda t: t == "monitor_operative",
            model_check=lambda _m: None,
        )
        with (
            patch("alp.cli.agent_cmd._get_manager", return_value=mgr),
            patch("alp.cli.agent_cmd._get_service", return_value=service),
        ):
            yield mgr
        mgr.close()

    @staticmethod
    def _run(*args: str):
        return CliRunner().invoke(cli, ["agents", *args])

    def test_create_dry_run_changes_nothing(self, env) -> None:
        result = self._run(
            "create", "-n", "scout", "--config-mcp", "github", "--dry-run"
        )
        assert result.exit_code == 0, result.output
        assert "Grant" in result.output or "+ config_mcp github" in result.output
        assert env.list_agents() == []

    def test_create_with_grants(self, env) -> None:
        result = self._run("create", "-n", "scout", "--connector", "gmail")
        assert result.exit_code == 0, result.output
        (agent,) = env.list_agents()
        assert env.connector_grant(agent["id"], "gmail") is not None

    def test_create_refuses_an_unknown_server(self, env) -> None:
        result = self._run("create", "-n", "scout", "--config-mcp", "nope")
        assert result.exit_code == 1
        assert "server_not_found" in result.output
        assert env.list_agents() == []

    def test_grant_access_and_revoke(self, env) -> None:
        assert self._run("create", "-n", "scout").exit_code == 0
        result = self._run(
            "grant", "scout", "--config-mcp", "github", "--tools", "a,b", "--yes"
        )
        assert result.exit_code == 0, result.output
        (agent,) = env.list_agents()
        assert env.config_mcp_grant(agent["id"], "github")["tool_selection"] == [
            "a",
            "b",
        ]
        shown = self._run("access", "scout")
        assert "github" in shown.output and "a, b" in shown.output
        result = self._run("revoke", "scout", "--config-mcp", "github", "--yes")
        assert result.exit_code == 0, result.output
        assert env.config_mcp_grant(agent["id"], "github") is None

    def test_tools_needs_exactly_one_grant(self, env) -> None:
        assert self._run("create", "-n", "scout").exit_code == 0
        result = self._run(
            "grant",
            "scout",
            "--config-mcp",
            "github",
            "--connector",
            "gmail",
            "--tools",
            "a",
        )
        assert result.exit_code == 2
        assert "exactly one" in result.output

    def test_ungranted_lists_agents_without_access(self, env) -> None:
        assert self._run("create", "-n", "bare").exit_code == 0
        assert self._run("create", "-n", "busy", "--connector", "gmail").exit_code == 0
        result = self._run("ungranted")
        assert "bare" in result.output
        assert "busy" not in result.output

    def test_delete_previews_then_archives(self, env) -> None:
        assert self._run("create", "-n", "scout").exit_code == 0
        preview = self._run("delete", "scout", "--dry-run")
        assert preview.exit_code == 0
        (agent,) = env.list_agents()
        assert agent["status"] != "archived"
        result = self._run("delete", "scout", "--yes")
        assert result.exit_code == 0, result.output
        assert env.get_agent(agent["id"])["status"] == "archived"


class TestAgentCommandResults:
    """Agent commands do what they report, and exit 1 when they do not."""

    @pytest.fixture
    def db_path(self, tmp_path):
        path = str(tmp_path / "agents.db")
        with patch(
            "alp.cli.agent_cmd._get_manager",
            side_effect=lambda: AgentManager(db_path=path),
        ):
            yield path

    @staticmethod
    def _run(*args: str):
        return CliRunner().invoke(cli, ["agents", *args])

    def test_stop_and_start_reach_a_running_scheduler(self, db_path) -> None:
        """The CLI is another process: only the shared database connects them."""
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent(
            "Demo", config={"schedule_type": "interval", "schedule_value": 0}
        )["id"]
        executor = MagicMock()
        scheduler = AgentScheduler(manager, executor)
        scheduler.register_agent(agent_id)

        assert self._run("stop", agent_id).exit_code == 0
        scheduler._check_due_agents()
        executor.execute_tick.assert_not_called()

        assert self._run("start", agent_id).exit_code == 0
        scheduler._check_due_agents()
        assert scheduler.wait_stopped()
        executor.execute_tick.assert_called_once_with(agent_id)
        manager.close()

    def test_start_leaves_a_running_tick_alone(self, db_path) -> None:
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent(
            "Demo", config={"schedule_type": "interval", "schedule_value": 60}
        )["id"]
        manager.start_tick(agent_id)

        assert self._run("start", agent_id).exit_code == 0
        assert manager.get_agent(agent_id)["status"] == "running"
        manager.close()

    @pytest.mark.parametrize("command", ["stop", "pause"])
    def test_pausing_waits_for_the_running_tick(self, db_path, command) -> None:
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent(
            "Demo", config={"schedule_type": "interval", "schedule_value": 60}
        )["id"]
        token = manager.start_tick(agent_id)

        result = self._run(command, agent_id)
        assert result.exit_code == 0
        assert "pauses when its current run ends" in " ".join(result.output.split())
        assert manager.get_agent(agent_id)["status"] == "running"

        # `start` takes the waiting pause back.
        assert self._run("start", agent_id).exit_code == 0
        assert not manager.get_agent(agent_id)["pause_pending"]

        assert self._run(command, agent_id).exit_code == 0
        manager.end_tick(agent_id, token)
        assert manager.get_agent(agent_id)["status"] == "paused"
        manager.close()

    def test_start_needs_a_schedule(self, db_path) -> None:
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent("Demo")["id"]
        manager.close()

        result = self._run("start", agent_id)

        assert result.exit_code == 1
        assert f"alp agents run {agent_id}" in result.output

    def test_learning_run_does_not_claim_success(self, db_path) -> None:
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent("Demo")["id"]
        manager.close()

        result = self._run("learning", agent_id, "--run")

        assert result.exit_code == 1
        assert "alp optimize skills" in result.output

    def test_search_finds_the_traces_of_an_agent(self, db_path, tmp_path) -> None:
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent("Demo")["id"]
        manager.close()
        config = ALPConfig()
        config.traces.db_path = str(tmp_path / "traces.db")
        store = TraceStore(config.traces.db_path)
        store.save(Trace(query="weather", agent=agent_id, result="sunny in Bremen"))
        store.close()

        with patch("alp.core.config.load_config", return_value=config):
            result = self._run("search", agent_id, "Bremen")

        assert result.exit_code == 0, result.output
        assert "weather" in result.output

    @pytest.mark.parametrize(
        "args",
        [
            ("info", "nope"),
            ("tasks", "nope"),
            ("pause", "nope"),
            ("resume", "nope"),
            ("start", "nope"),
            ("stop", "nope"),
            ("channels", "nope"),
            ("bind", "nope", "--slack", "#general"),
            ("search", "nope", "query"),
        ],
    )
    def test_unknown_agent_exits_1(self, db_path, args) -> None:
        result = self._run(*args)
        assert result.exit_code == 1, result.output
        assert "nope" in result.output

    @pytest.mark.parametrize("command", ["info", "channels"])
    def test_channel_secrets_are_not_printed(self, db_path, command) -> None:
        manager = AgentManager(db_path=db_path)
        agent_id = manager.create_agent("Demo")["id"]
        config = {"channel": "#general", "bot_token": "hidden-value"}
        manager.bind_channel(agent_id, "slack", config)
        manager.close()

        result = self._run(command, agent_id)

        assert result.exit_code == 0, result.output
        assert "#general" in result.output
        assert "bot_token" in result.output
        assert "hidden-value" not in result.output

    def test_bind_needs_a_channel(self, db_path) -> None:
        result = self._run("bind", "nope")
        assert result.exit_code == 2
        assert "--slack" in result.output
