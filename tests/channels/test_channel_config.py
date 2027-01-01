"""Tests for channel configuration — nested sub-configs and TOML loading."""

from __future__ import annotations

import tempfile
from pathlib import Path

from alp.core.config import (
    ChannelConfig,
    DiscordChannelConfig,
    EmailChannelConfig,
    SlackChannelConfig,
    TelegramChannelConfig,
    WebhookChannelConfig,
    load_config,
)


class TestChannelConfig:
    def test_defaults(self):
        cfg = ChannelConfig()
        assert cfg.enabled is False
        assert cfg.default_channel == ""
        assert cfg.default_agent == "simple"

    def test_nested_defaults(self):
        cfg = ChannelConfig()
        assert isinstance(cfg.telegram, TelegramChannelConfig)
        assert isinstance(cfg.discord, DiscordChannelConfig)
        assert isinstance(cfg.slack, SlackChannelConfig)
        assert isinstance(cfg.webhook, WebhookChannelConfig)
        assert isinstance(cfg.email, EmailChannelConfig)

    def test_telegram_defaults(self):
        cfg = TelegramChannelConfig()
        assert cfg.bot_token == ""
        assert cfg.parse_mode == "Markdown"
        assert not hasattr(cfg, "allowed_chat_ids")

    def test_every_inbound_channel_allows_nobody_by_default(self):
        cfg = ChannelConfig()
        for name in (
            "telegram",
            "discord",
            "slack",
            "email",
            "gmail",
            "whatsapp",
            "whatsapp_baileys",
            "bluebubbles",
            "twilio",
            "sendblue",
            "twitter",
        ):
            assert getattr(cfg, name).allowed_senders == [], name

    def test_discord_defaults(self):
        cfg = DiscordChannelConfig()
        assert cfg.bot_token == ""

    def test_slack_defaults(self):
        cfg = SlackChannelConfig()
        assert cfg.bot_token == ""
        assert cfg.app_token == ""

    def test_webhook_defaults(self):
        cfg = WebhookChannelConfig()
        assert cfg.url == ""
        assert cfg.secret == ""
        assert cfg.method == "POST"

    def test_email_defaults(self):
        cfg = EmailChannelConfig()
        assert cfg.smtp_host == ""
        assert cfg.smtp_port == 587
        assert cfg.imap_host == ""
        assert cfg.imap_port == 993
        assert cfg.username == ""
        assert cfg.password == ""
        assert cfg.use_tls is True


class TestTomlLoading:
    def _write_toml(self, content: str) -> Path:
        f = tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".toml",
            delete=False,
        )
        f.write(content)
        f.flush()
        f.close()
        return Path(f.name)

    def test_load_channel_top_level(self):
        path = self._write_toml("""
[channel]
enabled = true
default_channel = "telegram"
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.enabled is True
            assert cfg.channel.default_channel == "telegram"
        finally:
            path.unlink()

    def test_load_channel_telegram(self):
        path = self._write_toml("""
[channel]
enabled = true
default_channel = "telegram"

[channel.telegram]
bot_token = "123:ABC"
parse_mode = "HTML"
allowed_senders = ["111", 222]

[channel.sendblue]
webhook_secret = "sb-secret"
allowed_senders = ["+15551234567"]
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.telegram.bot_token == "123:ABC"
            assert cfg.channel.telegram.parse_mode == "HTML"
            assert cfg.channel.telegram.allowed_senders == ["111", 222]
            assert cfg.channel.sendblue.webhook_secret == "sb-secret"
            assert cfg.channel.sendblue.allowed_senders == ["+15551234567"]
        finally:
            path.unlink()

    def test_load_channel_discord(self):
        path = self._write_toml("""
[channel.discord]
bot_token = "discord-token"
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.discord.bot_token == "discord-token"
        finally:
            path.unlink()

    def test_load_channel_slack(self):
        path = self._write_toml("""
[channel.slack]
bot_token = "xoxb-slack"
app_token = "xapp-slack"
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.slack.bot_token == "xoxb-slack"
            assert cfg.channel.slack.app_token == "xapp-slack"
        finally:
            path.unlink()

    def test_load_channel_webhook(self):
        path = self._write_toml("""
[channel.webhook]
url = "https://example.com/hook"
secret = "s3cr3t"
method = "PUT"
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.webhook.url == "https://example.com/hook"
            assert cfg.channel.webhook.secret == "s3cr3t"
            assert cfg.channel.webhook.method == "PUT"
        finally:
            path.unlink()

    def test_load_channel_email(self):
        path = self._write_toml("""
[channel.email]
smtp_host = "smtp.example.com"
smtp_port = 465
username = "user@example.com"
password = "pass"
use_tls = false
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.email.smtp_host == "smtp.example.com"
            assert cfg.channel.email.smtp_port == 465
            assert cfg.channel.email.username == "user@example.com"
            assert cfg.channel.email.password == "pass"
            assert cfg.channel.email.use_tls is False
        finally:
            path.unlink()

    def test_default_channel_is_optional(self):
        """A [channel] section without default_channel leaves it empty."""
        path = self._write_toml("""
[channel]
enabled = false
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.enabled is False
            assert cfg.channel.default_channel == ""
        finally:
            path.unlink()

    def test_multiple_channel_configs(self):
        path = self._write_toml("""
[channel]
enabled = true
default_channel = "slack"

[channel.telegram]
bot_token = "tg-token"

[channel.slack]
bot_token = "slack-token"
""")
        try:
            cfg = load_config(path)
            assert cfg.channel.default_channel == "slack"
            assert cfg.channel.telegram.bot_token == "tg-token"
            assert cfg.channel.slack.bot_token == "slack-token"
        finally:
            path.unlink()


class TestBuildChannelKwargs:
    """Config→kwargs mappers must forward every enforced field."""

    def test_telegram_kwargs_leave_sender_checks_to_the_handler(self):
        from alp.system._channel_kwargs import build_channel_kwargs

        cfg = ChannelConfig()
        cfg.telegram.bot_token = "tok"
        cfg.telegram.allowed_senders = ["111"]
        kwargs = build_channel_kwargs(cfg, "telegram")
        assert kwargs == {"bot_token": "tok", "parse_mode": "Markdown"}

    def test_sendblue_forwards_the_webhook_secret(self):
        from alp.system._channel_kwargs import build_channel_kwargs

        cfg = ChannelConfig()
        cfg.sendblue.api_key_id = "key"
        cfg.sendblue.api_secret_key = "secret"
        cfg.sendblue.from_number = "+15550000000"
        cfg.sendblue.webhook_secret = "sb-secret"
        assert build_channel_kwargs(cfg, "sendblue") == {
            "api_key_id": "key",
            "api_secret_key": "secret",
            "from_number": "+15550000000",
            "webhook_secret": "sb-secret",
        }

    def test_sendblue_channel_built_from_config_has_the_secret(self, monkeypatch):
        from alp.channels.sendblue import SendBlueChannel
        from alp.system._channel_kwargs import build_channel_kwargs

        monkeypatch.delenv("SENDBLUE_WEBHOOK_SECRET", raising=False)
        cfg = ChannelConfig()
        cfg.sendblue.webhook_secret = "sb-secret"
        channel = SendBlueChannel(**build_channel_kwargs(cfg, "sendblue"))
        assert channel.webhook_secret == "sb-secret"

    def test_teams_forwards_the_tenant(self):
        from alp.system._channel_kwargs import build_channel_kwargs

        cfg = ChannelConfig()
        cfg.teams.app_id = "app"
        cfg.teams.app_password = "pw"
        cfg.teams.tenant_id = "tenant"
        assert build_channel_kwargs(cfg, "teams") == {
            "app_id": "app",
            "app_password": "pw",
            "tenant_id": "tenant",
        }

    def test_the_command_line_uses_the_same_settings(self):
        """Regression: `alp channel` had its own list, without the IMAP server."""
        from types import SimpleNamespace

        from alp.channels.email_channel import EmailChannel
        from alp.cli.channel_cmd import _get_channel
        from alp.core.registry import ChannelRegistry

        if not ChannelRegistry.contains("email"):
            ChannelRegistry.register_value("email", EmailChannel)
        cfg = ChannelConfig()
        cfg.email.imap_host = "imap.example.com"
        cfg.email.imap_port = 1993
        channel = _get_channel("email", SimpleNamespace(channel=cfg))
        assert (channel._imap_host, channel._imap_port) == ("imap.example.com", 1993)
